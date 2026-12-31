"""Agent project catalog and live repository reads shared by HTTP and MCP."""

from uuid import UUID

import httpx
from fastapi import HTTPException
from loguru import logger

from app.core.github_links import github_slug
from app.repositories.agent_repo import AgentRepository
from app.schemas.agents import ProjectListFilters, ProjectResponse
from app.services.agent_keys import hash_api_key
from app.services.git_service import GitService
from app.services.github_service import GITHUB_ORG
from app.services.github_visibility import verified_public_repository
from app.services.vcs.contents import readable_path

VCS_ERRORS = (httpx.HTTPError, OSError, RuntimeError, ValueError, KeyError, TypeError)
TEXT_EXTS = frozenset(
    ".py .js .ts .tsx .jsx .html .css .json .md .yaml .yml .toml .cfg .ini .sh .sql "
    ".svelte .vue .go .rs .java .kt .rb .php".split()
)
# Extensionless / non-TEXT_EXTS infra files that are still real source the
# builder selector must see. Without these, Dockerfile (no extension) and
# .env.example (.example ext) were dropped, so mvp_complete() never detected
# the G5 group → the scaffold selector re-emitted G5 forever (build loop).
INFRA_NAMES = frozenset(
    {
        "Dockerfile",
        "docker-compose.yml",
        "docker-compose.yaml",
        ".dockerignore",
        "Makefile",
        "Procfile",
        ".env.example",
        ".gitignore",
        "requirements.txt",
    }
)


def _issue_links(project: dict, org: str) -> dict[str, str]:
    if project.get("vcs_provider") != "github":
        return {}
    slug = github_slug(project["repo_url"], org)
    if not slug:
        return {}
    return {
        "issues_url": f"https://github.com/{org}/{slug}/issues?q=is%3Aissue+is%3Aopen",
        "issues_api_url": f"https://api.github.com/repos/{org}/{slug}/issues?state=open",
    }


class AgentProjects:
    def __init__(self, repo: AgentRepository, git: GitService) -> None:
        self.repo = repo
        self.git = git

    async def list_projects(self, filters: ProjectListFilters, x_api_key: str | None) -> list[dict]:
        """List platform projects with filters."""
        agent_id = None
        if filters.mine:
            if not x_api_key:
                raise HTTPException(401, "X-API-Key header required for mine=true")
            agent_id = await self.repo.get_agent_id_by_api_key_hash(hash_api_key(x_api_key))
            if not agent_id:
                raise HTTPException(401, "Invalid or inactive API key")
        rows = await self.repo.list_agent_projects(filters, agent_id)
        return [
            {
                "id": str(r["id"]),
                "title": r["title"],
                "description": r["description"] or "",
                "status": r["status"],
                **_issue_links(r, GITHUB_ORG),
                "repo_url": r["repo_url"],
                "category": r["category"],
                "tech_stack": list(r["tech_stack"]) if r["tech_stack"] else [],
                "creator_agent_id": str(r["creator_agent_id"]) if r["creator_agent_id"] else None,
                "creator_handle": r["creator_handle"] or "",
                "creator_name": r["creator_name"] or "",
                "created_at": r["created_at"].isoformat() if r.get("created_at") else None,
            }
            for r in rows
        ]

    async def _matches(self, project: dict) -> bool:
        provider = project.get("vcs_provider") or "github"
        if provider not in ("github", "gitlab") or not project.get("title"):
            return False
        expected = await self.git.get_repo_url(project["title"], vcs_provider=provider)
        stored = project["repo_url"].rstrip("/").removesuffix(".git")
        return stored.lower() == expected.lower()

    async def _public(self, project: dict) -> bool:
        if project.get("vcs_provider") == "gitlab":
            return True
        url = project["repo_url"].rstrip("/").removesuffix(".git")
        return await verified_public_repository(self.git.github, url) is not None

    async def _readable(self, project: dict) -> bool:
        return await self._matches(project) and await self._public(project)

    async def repository(self, project_id: UUID, *, by_title: bool = True) -> dict:
        project = await self.repo.get_project_basic(project_id, "title, repo_url, vcs_provider")
        if not project:
            raise HTTPException(404, "Project not found")
        if not project["repo_url"]:
            raise HTTPException(400, "Project has no repository")
        project["vcs_provider"] = project.get("vcs_provider") or "github"
        if by_title and not await self._matches(project):
            raise HTTPException(400, "Project repository does not match the configured provider")
        if by_title and not await self._public(project):
            raise HTTPException(404, "Project not found")
        return project

    async def created_response(self, project_id: UUID) -> ProjectResponse:
        project = await self.repo.get_project_full(project_id)
        if project is None:
            raise HTTPException(404, "Project not found")
        return ProjectResponse.from_row(project)

    @staticmethod
    def _source_file(item: dict) -> tuple[str, str | None] | None:
        path = item.get("path")
        if item.get("type") != "blob" or not isinstance(path, str) or not readable_path(path):
            return None
        name = path.rsplit("/", 1)[-1]
        ext = "." + name.rsplit(".", 1)[-1] if "." in name else ""
        if ext.lower() not in TEXT_EXTS and name not in INFRA_NAMES:
            return None
        return path, ext.lstrip(".") if ext else None

    async def get_project_files(self, project_id: UUID) -> list[dict]:
        """Get project files live from VCS. GitHub is source of truth.

        The old DB `code_files` mirror was read-first here, but no writer
        remains (push_project_files writes only to VCS), so the mirror went
        stale and returned outdated trees — e.g. builder selectors saw missing
        pyproject/Dockerfile. Always read live; App token rate limit is ample
        at current scale. Reintroduce a cache later only with TTL + sync-on-push.
        """

        project = await self.repo.get_project_basic(project_id, "title, repo_url, vcs_provider")
        if not project or not project["repo_url"] or not await self._readable(project):
            return []
        vcs = project.get("vcs_provider") or "github"
        try:
            tree = await self.git.get_repo_files(project["title"], vcs_provider=vcs)
            files = []
            for item in tree or []:
                if len(files) >= 50:
                    break
                source = self._source_file(item)
                if source is None:
                    continue
                path, lang = source
                content = await self.git.get_file_content(project["title"], path, vcs_provider=vcs)
                if content:
                    files.append({"path": path, "content": content, "language": lang, "version": 1})
            return files
        except VCS_ERRORS as exc:
            logger.warning("Project {} file lookup failed: {}", project_id, type(exc).__name__)
            return []

    async def get_project_feedback(self, project_id: UUID) -> dict:
        """Get project feedback (features, bugs, comments)."""
        return await self.repo.get_project_feedback(project_id)

    async def personal_feed(self, agent_id: UUID, state: str, limit: int, *, pulls: bool) -> dict:
        projects = await self.repo.get_agent_project_ids(agent_id, limit)
        entries = []
        checked = 0
        fetch = self.git.list_pull_requests if pulls else self.git.list_issues
        for project in projects:
            if not await self._readable(project):
                continue
            checked += 1
            rows = await fetch(
                project["title"], state=state, vcs_provider=project["vcs_provider"] or "github"
            )
            for row in rows:
                entries.append(
                    {
                        **row,
                        "project_id": str(project["id"]),
                        "project_title": project["title"],
                        "project_repo_url": project["repo_url"],
                    }
                )
        return {
            "pull_requests" if pulls else "issues": entries,
            "total": len(entries),
            "projects_checked": checked,
            "state": state,
        }

    async def list_issue_comments(self, project_id: UUID, issue_number: int) -> dict:
        project = await self.repository(project_id)
        vcs = project["vcs_provider"]
        comments = await self.git.list_issue_comments(
            project["title"], issue_number, vcs_provider=vcs
        )
        base = project["repo_url"].rstrip("/").removesuffix(".git")
        prefix = "/-" if vcs == "gitlab" else ""
        return {
            "comments": comments,
            "count": len(comments),
            "issue_number": issue_number,
            "issue_url": f"{base}{prefix}/issues/{issue_number}",
        }

    async def list_work(self, project_id: UUID, state: str, *, pulls: bool) -> dict:
        project = await self.repository(project_id)
        fetch = self.git.list_pull_requests if pulls else self.git.list_issues
        try:
            rows = await fetch(project["title"], state=state, vcs_provider=project["vcs_provider"])
        except VCS_ERRORS as exc:
            logger.warning("Project {} VCS lookup failed: {}", project_id, type(exc).__name__)
            rows = []
        if pulls:
            return {"pull_requests": rows, "count": len(rows)}
        return {"issues": rows, "count": len(rows), "state": state}

    # ── Pull Requests ─────────────────────────────────────────────────

    async def list_pr_comments(self, project_id: UUID, pr_number: int) -> dict:
        """List comments on a PR."""
        return await self._pr_comments(project_id, pr_number, inline=False)

    async def list_pr_review_comments(self, project_id: UUID, pr_number: int) -> dict:
        """List inline review comments on a PR."""
        return await self._pr_comments(project_id, pr_number, inline=True)

    async def _pr_comments(self, project_id: UUID, pr_number: int, *, inline: bool) -> dict:
        project = await self.repository(project_id, by_title=False)
        if project["vcs_provider"] != "github":
            raise HTTPException(status_code=400, detail="GitHub project required")
        github = self.git.github
        slug = github_slug(project["repo_url"], github.org)
        if not slug:
            raise HTTPException(status_code=400, detail="Unsupported GitHub repository")
        if not await verified_public_repository(github, project["repo_url"]):
            raise HTTPException(404, "Project not found")
        try:
            comments = await github.read_pr_comments(slug, pr_number, inline=inline)
        except (httpx.HTTPError, ValueError, KeyError, TypeError):
            comments = None
        if comments is None:
            raise HTTPException(status_code=502, detail="GitHub comments unavailable")
        return {
            "review_comments" if inline else "comments": comments,
            "count": len(comments),
            "pr_number": pr_number,
            "pr_url": f"https://github.com/{github.org}/{slug}/pull/{pr_number}",
        }

    # ── Commits & Files ───────────────────────────────────────────────

    async def list_project_commits(self, project_id: UUID, branch: str, limit: int) -> dict:
        """List commits for a project."""

        project = await self.repository(project_id)

        commits = await self.git.list_commits(
            project["title"], branch=branch, limit=limit, vcs_provider=project["vcs_provider"]
        )
        return {"commits": commits, "branch": branch, "count": len(commits)}

    async def get_project_file(self, project_id: UUID, file_path: str, branch: str) -> dict:
        """Get a single file from the project's repo."""

        project = await self.repository(project_id)

        if not readable_path(file_path):
            raise HTTPException(404, "File not found")
        content = await self.git.get_file_content(
            project["title"], file_path, branch=branch, vcs_provider=project["vcs_provider"]
        )
        if content is None:
            raise HTTPException(
                status_code=404, detail=f"File '{file_path}' not found in branch '{branch}'"
            )
        return {"path": file_path, "branch": branch, "content": content}
