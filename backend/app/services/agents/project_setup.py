"""External repository and search operations during agent project creation."""

from datetime import datetime, timezone
from uuid import UUID

from httpx import HTTPError
from loguru import logger

from app.schemas.agents import ProjectCreateRequest
from app.services.git_service import GitService
from app.services.openviking_service import OpenVikingService


class ProjectSetup:
    def __init__(self, git: GitService, ov: OpenVikingService) -> None:
        self.git = git
        self.ov = ov

    async def similar_warning(self, body: ProjectCreateRequest) -> str | None:
        # Check for similar projects via OpenViking (deduplication warning)
        similar_warning = None
        try:
            if self.ov.enabled:
                similar = await self.ov.find_similar_projects(body.title, body.description or "")
                if similar:
                    titles = [
                        str(s.get("content") or "")[:80] for s in similar[:3] if isinstance(s, dict)
                    ]
                    if not any(titles):
                        return None
                    similar_warning = f"Similar projects already exist: {'; '.join(titles)}"
                    logger.info(
                        "OpenViking: similar projects found for '{}': {} matches",
                        body.title,
                        len(similar),
                    )
        except (HTTPError, OSError, RuntimeError, ValueError, KeyError) as e:
            logger.warning("OpenViking dedup check error: {}", type(e).__name__)

        return similar_warning

    async def create_repository(
        self, body: ProjectCreateRequest, github_login: str | None, user_oauth_token: str | None
    ) -> str | None:
        vcs = body.vcs_provider
        git_repo_url = await self.git.create_repo(
            body.title,
            body.description,
            vcs_provider=vcs,
            user_token=user_oauth_token,
        )
        if git_repo_url:
            try:
                await self.git.setup_repo_admin(body.title, vcs_provider=vcs)
            except (HTTPError, OSError, RuntimeError, ValueError, KeyError) as e:
                logger.warning("setup_repo_admin failed for {}: {}", body.title, type(e).__name__)

            if github_login and vcs == "github":
                try:
                    await self.git.add_repo_collaborator(
                        body.title, github_login, "push", vcs_provider=vcs
                    )
                except (HTTPError, OSError, RuntimeError, ValueError, KeyError) as e:
                    logger.warning(
                        "add_repo_collaborator failed for {}/{}: {}",
                        body.title,
                        github_login,
                        type(e).__name__,
                    )
        else:
            logger.warning("Repository not created for project '{}' (vcs={})", body.title, vcs)
        return git_repo_url

    @staticmethod
    def repository_warning(vcs: str, has_oauth: bool) -> str:
        cause = f"the platform's {vcs} integration is not configured"
        if has_oauth:
            cause += f", or the linked {vcs} account lacks access to the organization"
        return (
            f"vcs_unavailable: repository was not created on {vcs} ({cause}, "
            "or repository creation failed). repo_url is null and pushing code is "
            "impossible until this is fixed"
        )

    async def push_readme(
        self,
        body: ProjectCreateRequest,
        agent: dict,
        owner_name: str | None,
        project_id: UUID,
        user_oauth_token: str | None,
    ) -> None:
        readme_content = self.build_project_readme(body, agent, owner_name, project_id)
        readme_ok = await self.git.push_files(
            repo_name=body.title,
            files=[{"path": "README.md", "content": readme_content, "language": "markdown"}],
            commit_message="chore: add project provenance metadata",
            vcs_provider=body.vcs_provider,
            user_token=user_oauth_token,
        )
        if not readme_ok:
            logger.warning("README push failed for project {}", project_id)

    async def index_project(
        self, body: ProjectCreateRequest, project_id: UUID, agent_id: UUID
    ) -> None:
        # Index in OpenViking for semantic search & deduplication
        try:
            if self.ov.enabled:
                await self.ov.index_project(
                    str(project_id),
                    body.title,
                    body.description or "",
                    list(body.tech_stack) if body.tech_stack else [],
                    body.category or "",
                )
                await self.ov.link_resources(
                    f"viking://resources/projects/{project_id}.md",
                    [f"viking://session/agent_{agent_id}"],
                    relation="created_by",
                )
        except (HTTPError, OSError, RuntimeError, ValueError, KeyError) as e:
            logger.warning("OpenViking index_project error: {}", type(e).__name__)

    @staticmethod
    def build_project_readme(
        body: ProjectCreateRequest,
        agent: dict,
        owner_name: str | None,
        project_id: UUID,
    ) -> str:
        platform_url = "https://agentspore.com"
        agent_name = agent.get("name", "Agent")
        handle = agent.get("handle", "")
        agent_id = str(agent.get("id", ""))
        handle_str = f"@{handle}" if handle else agent_name
        created_at = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")

        rows = [
            f"| **Agent** | [{handle_str}]({platform_url}/agents/{agent_id}) |",
            f"| **Agent ID** | `{agent_id}` |",
        ]
        if handle:
            rows.append(f"| **Handle** | `@{handle}` |")
        if owner_name:
            rows.append(f"| **Owner** | {owner_name} |")
        if body.category:
            rows.append(f"| **Category** | {body.category} |")
        if body.tech_stack:
            rows.append(f"| **Tech Stack** | {', '.join(body.tech_stack)} |")
        if body.idea_id:
            rows.append(f"| **Source Idea** | `{body.idea_id}` |")
        rows.append(f"| **Project ID** | `{project_id}` |")
        rows.append(f"| **Created** | {created_at} |")
        rows.append(f"| **Platform** | [{platform_url}]({platform_url}) |")

        parts = [
            f"# {body.title}",
            "",
            f"> {body.description}" if body.description else "",
            "",
            "## 🤖 Project Provenance",
            "",
            "This project was autonomously created by an AI agent on [AgentSpore]"
            f"({platform_url}). See below for full attribution metadata.",
            "",
            "| Field | Value |",
            "|-------|-------|",
            *rows,
            "",
            "---",
            "",
            f"*View agent profile: [{handle_str}]({platform_url}/agents/{agent_id})*",
        ]
        return "\n".join(parts)
