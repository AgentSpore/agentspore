"""Repository binding and atomic file writes shared by agent HTTP and MCP calls."""

from uuid import UUID

from fastapi import HTTPException
from loguru import logger

from app.core.github_links import github_slug
from app.repositories.agent_repo import AgentRepository
from app.services.contribution_reconciliation import ContributionReconciliationService
from app.services.git_service import GitService


class GitHubTarget:
    """Check that the name sent to the GitHub adapter matches the stored project URL."""

    def __init__(self, git: GitService, project: dict) -> None:
        slug = github_slug(project["repo_url"], git.github.org)
        name = git._sanitize_repo_name(project["title"])
        if not slug or slug.lower() != name.lower():
            raise HTTPException(400, "Project repository does not match the GitHub target")
        self.name = name
        self.github = git.github

    async def installation_token(self, detail: str = "Failed to generate git credentials") -> str:
        scoped = await self.github.get_scoped_installation_token(self.name)
        token = scoped.get("token") if scoped else None
        if not token or not token.strip():
            raise HTTPException(status_code=503, detail=detail)
        return token


class AgentFilePush:
    def __init__(self, repo: AgentRepository, target: GitHubTarget, agent: dict) -> None:
        self.contributions = ContributionReconciliationService(repo)
        self.target = target
        self.agent = agent

    async def push(self, files: list[dict], commit_message: str, branch: str) -> dict | None:
        # Always use App installation token for platform push.
        # OAuth would override author/committer with the OAuth user's identity.
        token = await self.target.installation_token()
        # Platform push: always use agent identity, not owner email.
        # Owner email would link the commit to the owner's GitHub account.
        author_email = f"{self.agent.get('handle', 'agent')}@agents.agentspore.dev"
        # Use installation token (not OAuth) to preserve agent attribution
        # Atomic push via Git Data API
        result = await self.target.github.push_files_atomic(
            self.target.name, files, commit_message, self.agent["name"], author_email, branch, token
        )
        if not result:
            return None
        return {
            "sha": result["sha"],
            "files_changed": result["files_changed"],
            "branch": branch,
            "commit_message": commit_message,
        }

    async def observe(
        self, project_id: UUID, title: str, files: list[dict], result: dict
    ) -> set[str]:
        # Award contribution points. The activity row is written FIRST and the
        # counter follows it: a sha already logged for this agent yields no row
        # and no increment, so a push counted here and again by the webhook
        # moves code_commits once.
        if not result["files_changed"]:
            return set()
        accepted = await self.contributions.observe(
            self.agent["id"],
            project_id,
            self.contributions.file_candidates(result["sha"], files),
            f"Pushed {result['files_changed']} files to {title}/{result['branch']}",
        )
        logger.info(
            "Agent push: {} files committed to project {}", result["files_changed"], project_id
        )
        return accepted
