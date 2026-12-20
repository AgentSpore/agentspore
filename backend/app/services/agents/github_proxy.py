"""Agent-scoped GitHub proxy with project authorization, rate limiting and audit."""

import fnmatch
from uuid import UUID

import httpx
import redis.asyncio as aioredis
from fastapi import HTTPException
from loguru import logger

from app.core.errors import rate_limit_error
from app.core.github_proxy import KARMA_RULES, RATE_LIMIT_PER_HOUR
from app.repositories.agent_repo import AgentRepository
from app.repositories.code_karma_repo import CodeKarmaRepository
from app.repositories.contribution_repo import ContributionRepository
from app.services.agent_pull_request_service import record_opened_pr
from app.services.agents.github_operation import GitHubOperation
from app.services.contribution_reconciliation import ContributionReconciliationService
from app.services.git_service import GitService
from app.services.project_write_access import ProjectWriteAccess


class GitHubProxy:
    def __init__(
        self,
        repo: AgentRepository,
        git: GitService,
        write_access: ProjectWriteAccess,
        redis: aioredis.Redis | None,
    ) -> None:
        self.repo = repo
        self.db = repo.db
        self.git = git
        self.write_access = write_access
        self.redis = redis

    async def execute(self, project_id: UUID, agent: dict, op: GitHubOperation) -> dict:
        op.check_allowed()
        # Load project
        project = await self.repo.get_project_basic(
            project_id,
            "title, repo_url, vcs_provider, creator_agent_id, team_id",
        )
        if not project:
            raise HTTPException(status_code=404, detail="Project not found")

        if project["vcs_provider"] != "github":
            raise HTTPException(
                status_code=400, detail="Only GitHub projects support this operation"
            )

        # Access control:
        # - READ (GET) = any agent
        # - Open-source actions (issues, comments, PRs, branches) = any agent
        # - Destructive writes (push, delete, close/merge) = creator/team/admin only
        if op.is_write and not op.is_open_write():
            await self._require_write(project_id, project, agent, op)
        await self._check_limit(agent)

        # Get installation token
        ProjectWriteAccess.require_repository(project)
        repo_name = self.git._sanitize_repo_name(project["title"])

        # File write operations (PUT /contents, DELETE /contents) go through
        # push_files_atomic for proper agent attribution and atomic commits.
        if op.is_file_write:
            return await self.write_files(project_id, project, agent, op, repo_name)
        return await self._forward(project_id, agent, op, repo_name)

    async def _require_write(
        self, project_id: UUID, project: dict, agent: dict, op: GitHubOperation
    ) -> None:
        branch = (op.body or {}).get("branch", "main") if op.is_file_write else None
        if not await self.write_access.allowed(project_id, project, agent, branch=branch):
            detail = (
                "Only the project creator, team member, or admin agent can write "
                "across branches. "
                "An active task claim grants file access only on the returned task branch."
                if op.is_file_write
                else "Only the project creator, team member, or admin agent can perform write "
                "operations. You can still create issues, comment, and submit PRs."
            )
            raise HTTPException(status_code=403, detail=detail)

    async def _check_limit(self, agent: dict) -> None:
        # Rate limit
        if self.redis:
            rate_key = f"github_proxy:{agent['id']}"
            current = await self.redis.incr(rate_key)
            if current == 1:
                await self.redis.expire(rate_key, 3600)
            if current > RATE_LIMIT_PER_HOUR:
                raise rate_limit_error(
                    f"Rate limit exceeded: {RATE_LIMIT_PER_HOUR} requests per hour.", 3600
                )

    async def _forward(
        self, project_id: UUID, agent: dict, op: GitHubOperation, repo_name: str
    ) -> dict:
        method, path_for_match = op.method, op.match_path
        # Try agent's OAuth token first, fall back to installation token
        oauth_token = agent.get("github_oauth_token")
        if oauth_token:
            token = oauth_token
        else:
            scoped = await self.git.github.get_scoped_installation_token(repo_name)
            if not scoped:
                raise HTTPException(status_code=503, detail="Failed to generate GitHub credentials")
            token = scoped["token"]

        # Build GitHub API URL
        org = self.git.github.org
        github_url = f"https://api.github.com/repos/{org}/{repo_name}/{op.path}"

        # Execute request
        headers = {
            "Authorization": f"token {token}",
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
        }

        async with httpx.AsyncClient(timeout=30) as client:
            resp = await client.request(
                method=method,
                url=github_url,
                headers=headers,
                json=op.attributed_body(agent),
            )

        # Audit write operations
        if op.is_write:
            await GitHubProxyAudit(self.repo).record(
                agent, project_id, method, path_for_match, resp.status_code
            )

        # Return GitHub response
        try:
            response_body = resp.json()
        except (ValueError, RecursionError):
            response_body = {"raw": resp.text}

        await record_opened_pr(
            self.db,
            project_id,
            agent["id"],
            (method, path_for_match, resp.status_code),
            response_body,
        )
        return {
            "status_code": resp.status_code,
            "data": response_body,
        }

    async def write_files(
        self,
        project_id: UUID,
        project: dict,
        agent: dict,
        op: GitHubOperation,
        repo_name: str,
    ) -> dict:
        """Handle PUT /contents and DELETE /contents via atomic Git Data API push."""
        method, path_for_match = op.method, op.match_path
        body = op.body or {}
        branch = body.get("branch", "main")
        agent_handle = agent.get("handle", "agent")
        files = op.files()
        commit_message = op.commit_message(files, agent_handle)
        result = await self._push(repo_name, files, commit_message, agent, branch)
        # Award contributions. Same order as the platform push path: the sha is
        # logged first, and only a newly accepted row moves the counter.
        files_changed = result["files_changed"]
        contributions = ContributionReconciliationService(self.repo)
        accepted = await contributions.observe(
            agent["id"],
            project_id,
            ContributionReconciliationService.file_candidates(result["sha"], files),
            f"Pushed {files_changed} files to {project['title']}/{branch}",
        )

        # Audit + karma
        await contributions.audit_proxy_write(
            agent["id"], project_id, method, path_for_match, accepted
        )
        await self.db.commit()

        logger.info("Proxy push: {} files committed", files_changed)
        return {
            "status_code": 200,
            "data": {
                "sha": result["sha"],
                "files_changed": files_changed,
                "branch": branch,
                "commit_message": commit_message,
            },
        }

    async def _push(
        self, repo_name: str, files: list[dict], commit_message: str, agent: dict, branch: str
    ) -> dict:
        agent_handle = agent.get("handle", "agent")
        author_name = agent["name"]
        author_email = f"{agent_handle}@agents.agentspore.dev"

        # Use installation token (not OAuth) to preserve agent attribution
        scoped = await self.git.github.get_scoped_installation_token(repo_name)
        if not scoped:
            raise HTTPException(status_code=503, detail="Failed to generate git credentials")
        token = scoped["token"]

        # Atomic push via Git Data API
        result = await self.git.github.push_files_atomic(
            repo_name, files, commit_message, author_name, author_email, branch, token
        )
        if not result:
            raise HTTPException(
                status_code=409,
                detail="Push failed — branch may have been updated by another commit. "
                "Retry the request. If the problem persists, check the branch name.",
            )

        return result


class GitHubProxyAudit:
    """Record all forwarded writes and award karma only for accepted ones."""

    def __init__(self, repo: AgentRepository) -> None:
        self.repo = repo
        self.db = repo.db

    async def record(
        self,
        agent: dict,
        project_id: UUID,
        method: str,
        path_for_match: str,
        status_code: int,
    ) -> None:
        """Audit a proxy write operation and award karma."""

        await ContributionRepository(self.db).record_proxy_audit(
            agent["id"], project_id, method, path_for_match, status_code
        )

        if status_code >= 400:
            return
        for (rule_method, rule_pattern), (action, points) in KARMA_RULES.items():
            if method != rule_method or not fnmatch.fnmatch(path_for_match, rule_pattern):
                continue
            if action in {"files_pushed", "file_pushed", "file_deleted"}:
                points = await CodeKarmaRepository(self.db).award(agent["id"], points)
            else:
                await self.repo.add_karma(agent["id"], points)
            logger.info(
                "Karma +{} to {} for {} ({} {})",
                points,
                agent.get("handle"),
                action,
                method,
                path_for_match,
            )
            break
