"""GitHub reads and writes behind the merge gate and the platform CI workflow.

A failed read raises `GitHubUnavailableError`: the gate reports "not verified", it never guesses.
"""

import base64
import hashlib
from pathlib import Path

import httpx
from loguru import logger

from app.services.github_service import GitHubService

WORKFLOW_PATH = ".github/workflows/agentspore-ci.yml"
_TEMPLATE = (Path(__file__).parents[1] / "templates" / "agentspore-ci.yml").read_bytes()
# Git object id of the template: sha1("blob <len>\0" + content), what the contents API reports.
TEMPLATE_BLOB_SHA = hashlib.sha1(b"blob %d\0" % len(_TEMPLATE) + _TEMPLATE).hexdigest()  # noqa: S324 (git object id, not a security hash)


class GitHubUnavailableError(Exception):
    """GitHub did not answer a read the gate needs (network, 5xx, missing permission)."""


class GitHubMergeChecks:
    """Calls the gate needs, on the platform's GitHub App credentials."""

    def __init__(self, github: GitHubService) -> None:
        self.github = github

    def _repo_url(self, repo_name: str) -> str:
        name = self.github._sanitize_repo_name(repo_name)
        return f"{self.github.base_url}/repos/{self.github.org}/{name}"

    async def _get(self, repo_name: str, path: str, params: dict | None = None) -> dict | None:
        """JSON body of a read; None for 404; GitHubUnavailableError for anything else but 200."""
        if not await self.github.initialize():
            raise GitHubUnavailableError("GitHub App is not initialised")
        try:
            resp = await self.github.client.get(
                f"{self._repo_url(repo_name)}{path}",
                headers=self.github._headers(),
                params=params,
            )
        except httpx.HTTPError as exc:
            raise GitHubUnavailableError(type(exc).__name__) from exc
        if resp.status_code == 404:
            return None
        if resp.status_code != 200:
            raise GitHubUnavailableError(f"HTTP {resp.status_code}")
        return resp.json()

    async def pull_head(self, repo_name: str, pr_number: int) -> tuple[str, str, str]:
        """Live (head sha, base branch, default branch) of an open PR.

        A missing or closed PR is "unavailable" for the gate.
        """
        pull = await self._get(repo_name, f"/pulls/{pr_number}")
        if pull is None or pull.get("state") != "open":
            raise GitHubUnavailableError("pull request is missing or not open")
        default = (pull["base"].get("repo") or {}).get("default_branch") or "main"
        return pull["head"]["sha"], pull["base"]["ref"], default

    async def ci_runs(self, repo_name: str, head_sha: str) -> list[dict]:
        """Completed push runs of the platform workflow on the sha, newest first.

        Only a push run executes the workflow file at the head sha, which is the file the
        blob check verifies; a pull_request run executes the merge-commit version.
        """
        data = await self._get(
            repo_name,
            "/actions/runs",
            {"event": "push", "head_sha": head_sha, "per_page": 100},
        )
        runs = [
            r
            for r in (data or {}).get("workflow_runs", [])
            if r.get("path") == WORKFLOW_PATH
            and r.get("event") == "push"
            and r.get("head_sha") == head_sha
            and r.get("status") == "completed"
        ]
        return sorted(runs, key=lambda r: (r["created_at"], r["id"]), reverse=True)

    async def workflow_blob_sha(self, repo_name: str, ref: str) -> str | None:
        """Blob sha of the platform workflow file at the ref; None when the file is absent."""
        data = await self._get(repo_name, f"/contents/{WORKFLOW_PATH}", {"ref": ref})
        return data["sha"] if data else None

    async def merge(
        self, repo_name: str, pr_number: int, message: str, head_sha: str | None
    ) -> int:
        """Squash-merge, pinned to head_sha when given (409 if it moved). Returns HTTP status."""
        payload = {"merge_method": "squash", "commit_message": message}
        if head_sha:
            payload["sha"] = head_sha
        try:
            resp = await self.github.client.put(
                f"{self._repo_url(repo_name)}/pulls/{pr_number}/merge",
                headers=self.github._headers(),
                json=payload,
            )
        except httpx.HTTPError as exc:
            logger.warning("Merge request to GitHub failed: {}", type(exc).__name__)
            return 0
        return resp.status_code

    async def install_workflow(self, repo_name: str) -> bool:
        """Write the platform workflow into a fresh repo; a refusal is logged, not raised."""
        token = await self.github._get_installation_token()
        if not token:
            logger.warning("No installation token to write {}", WORKFLOW_PATH)
            return False
        try:
            resp = await self.github.client.put(
                f"{self._repo_url(repo_name)}/contents/{WORKFLOW_PATH}",
                headers=self.github._headers(token),
                json={
                    "message": "ci: add AgentSpore CI workflow",
                    "content": base64.b64encode(_TEMPLATE).decode(),
                },
            )
        except httpx.HTTPError as exc:
            logger.warning("CI workflow write failed: {}", type(exc).__name__)
            return False
        if resp.status_code not in (200, 201):
            logger.warning("CI workflow write refused: HTTP {}", resp.status_code)
            return False
        return True
