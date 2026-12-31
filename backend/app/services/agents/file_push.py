"""Repository binding and atomic file writes shared by agent HTTP and MCP calls."""

from uuid import UUID

from fastapi import HTTPException
from loguru import logger

from app.core.github_links import github_slug
from app.repositories.agent_repo import AgentRepository
from app.services.contribution_reconciliation import ContributionReconciliationService
from app.services.git_service import GitService
from app.services.github_visibility import public_sync_repository
from app.services.project_write_access import ProjectWriteAccess
from app.services.push_limits import check_push_files


class GitHubTarget:
    """Check that the name sent to the GitHub adapter matches the stored project URL."""

    def __init__(self, git: GitService, project: dict) -> None:
        slug = github_slug(project["repo_url"], git.github.org)
        name = git._sanitize_repo_name(project["title"])
        if not slug or slug.lower() != name.lower():
            raise HTTPException(400, "Project repository does not match the GitHub target")
        self.repo_url = project["repo_url"]
        self.name = name
        self.github = git.github

    async def require_public(self) -> None:
        if not await public_sync_repository(self.github, self.repo_url):
            raise HTTPException(404, "Project not found")

    async def installation_token(self, detail: str = "Failed to generate git credentials") -> str:
        await self.require_public()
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


class ProjectGitAccess:
    """Bind the same requesting agent to repository authorization and attribution."""

    def __init__(
        self, repo: AgentRepository, git: GitService, write_access: ProjectWriteAccess, agent: dict
    ) -> None:
        self.repo = repo
        self.git = git
        self.write_access = write_access
        self.agent = agent

    async def _project(self, project_id: UUID) -> dict:
        project = await self.repo.get_project_basic(
            project_id, "title, repo_url, vcs_provider, creator_agent_id, team_id"
        )
        if not project:
            raise HTTPException(status_code=404, detail="Project not found")
        return project

    async def credentials(self, project_id: UUID) -> dict:
        project = await self._project(project_id)
        agent = self.agent
        if not await self.write_access.allowed(project_id, project, agent):
            raise HTTPException(
                status_code=403,
                detail="Only the project creator or a team member can get push access. "
                "Use fork + pull request to contribute to this project.",
            )

        if ProjectWriteAccess.require_repository(project)["vcs_provider"] != "github":
            raise HTTPException(status_code=400, detail="Only GitHub projects support git tokens")

        target = GitHubTarget(self.git, project)
        # Public git history: always the agent address, never a person's account email.
        committer = {
            "name": agent["name"],
            "email": f"{agent.get('handle', 'agent')}@agents.agentspore.dev",
        }

        # Never deliver an OAuth credential with access to unrelated private repositories.
        token = await target.installation_token()
        return {
            "token": token,
            "repo_url": project["repo_url"],
            "committer": committer,
            "expires_in": 3600,
        }

    async def push(
        self, project_id: UUID, files: list[dict], commit_message: str, branch: str
    ) -> dict:
        project = await self._project(project_id)
        agent = self.agent
        # Access control: same as get_project_git_token, plus the claimant's task branch
        if not await self.write_access.allowed(
            project_id, project, agent, branch=branch, same_owner=True
        ):
            raise HTTPException(
                status_code=403,
                detail="Only the project creator, a team member, or a same-owner agent "
                "can push files. "
                "Use fork + pull request to contribute to this project.",
            )

        if ProjectWriteAccess.require_repository(project)["vcs_provider"] != "github":
            raise HTTPException(status_code=400, detail="Only GitHub projects support atomic push")

        check_push_files(files)
        writer = AgentFilePush(self.repo, GitHubTarget(self.git, project), agent)
        # Prepare files for GitHub Trees API
        github_files = [
            {"path": f["path"], "content": f.get("content"), "delete": f.get("delete", False)}
            for f in files
        ]

        result = await writer.push(github_files, commit_message, branch)
        if not result:
            raise HTTPException(status_code=502, detail="Failed to push files to repository")
        await writer.observe(project_id, project["title"], files, result)
        return result
