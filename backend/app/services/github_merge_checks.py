"""GitHub reads and the merge call behind the merge gate.

A failed read raises `GitHubUnavailableError`: the gate reports "not verified", it never guesses.
"""

import re
from urllib.parse import quote

import httpx
from loguru import logger

from app.services.github_service import GitHubService
from app.services.github_visibility import public_metadata
from app.services.repo_ci_template import WORKFLOW_PATH

REVERT_PAGES = 5
REVERT_PAGE_SIZE = 100
COMPARE_FILES_LIMIT = 300
MERGE_OK = "ok"
REVERTED = "reverted"
OFF_DEFAULT = "merge_not_on_default"


class GitHubUnavailableError(Exception):
    """GitHub did not answer a read the gate needs (network, 5xx, missing permission)."""


class PullRequestNotOpenError(GitHubUnavailableError):
    """The PR is merged, closed or missing: a retry cannot change that."""


class DraftPullRequestError(Exception):
    """The author has not marked the open PR ready for review."""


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
        try:
            return resp.json()
        except ValueError as exc:
            raise GitHubUnavailableError("response is not JSON") from exc

    async def _pull(self, repo_name: str, pr_number: int) -> dict:
        pull = await self._get(repo_name, f"/pulls/{pr_number}")
        if pull is None:
            raise PullRequestNotOpenError("pull request is missing")
        return pull

    @staticmethod
    def _bases(pull: dict) -> tuple[str, str]:
        default = (pull["base"].get("repo") or {}).get("default_branch") or "main"
        return pull["base"]["ref"], default

    async def pull_head(self, repo_name: str, pr_number: int) -> tuple[str, str, str]:
        """Live (head sha, base branch, default branch) of an open PR.

        A missing or closed PR raises PullRequestNotOpenError.
        """
        pull = await self._pull(repo_name, pr_number)
        if pull.get("state") != "open":
            raise PullRequestNotOpenError("pull request is not open")
        if pull.get("draft") is True:
            raise DraftPullRequestError
        return (pull["head"]["sha"], *self._bases(pull))

    async def pull_base(self, repo_name: str, pr_number: int) -> tuple[str, str]:
        """(base branch, default branch) of a PR in any state, read again after the merge."""
        return self._bases(await self._pull(repo_name, pr_number))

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

    async def changed_files(self, repo_name: str, base: str, head_sha: str) -> list[str] | None:
        """New and previous names of the files the head changes against the base branch.

        None when the list may be incomplete: GitHub returns at most 300 files for a whole
        comparison, on its first page.
        """
        data = await self._get(repo_name, f"/compare/{quote(base)}...{head_sha}")
        if not isinstance(data, dict):
            raise GitHubUnavailableError("compare is missing or not an object")
        files = data.get("files")
        if not isinstance(files, list) or len(files) >= COMPARE_FILES_LIMIT:
            return None
        names: list[str] = []
        for item in files:
            self._expect(
                isinstance(item, dict) and isinstance(item.get("filename"), str),
                "file without a name",
            )
            names += filter(None, (item["filename"], item.get("previous_filename")))
        return names

    @staticmethod
    def _reverts(message: str, merge_sha: str, slug: str, pr_number: int) -> bool:
        """Git's "This reverts commit <sha>", or the revert button's "Reverts <org>/<repo>#<n>"."""
        for found in re.findall(r"This reverts commit ([0-9a-f]{7,40})", message, re.IGNORECASE):
            if merge_sha.lower().startswith(found.lower()):
                return True
        button = rf"\bReverts\s+{re.escape(slug)}#{pr_number}(?!\d)"
        return re.search(button, message, re.IGNORECASE) is not None

    async def verify_merge(self, repo_name: str, merge_sha: str, pr_number: int) -> str | None:
        """MERGE_OK, REVERTED or OFF_DEFAULT for a merge commit; None when the page cap hit.

        The merge must be an ancestor of the default branch (compare says identical or ahead);
        the commits after it are scanned for a revert. A repository GitHub does not know is
        "unavailable"; a commit it does not know is off the default branch.
        """
        slug = f"{self.github.org}/{self.github._sanitize_repo_name(repo_name)}"
        repo = await self._get(repo_name, "")
        if repo is None:
            raise GitHubUnavailableError("repository is missing")
        self._expect(public_metadata(repo, slug), "public repository not verified")
        default = repo.get("default_branch")
        self._expect(isinstance(default, str) and bool(default), "repository has no default branch")
        for page in range(1, REVERT_PAGES + 1):
            cmp = await self._get(
                repo_name,
                f"/compare/{merge_sha}...{default}",
                {"per_page": REVERT_PAGE_SIZE, "page": page},
            )
            if cmp is None:
                return OFF_DEFAULT
            self._expect(isinstance(cmp, dict), "compare is not an object")
            status = cmp.get("status")
            self._expect(isinstance(status, str), "compare status is not a string")
            if status not in ("identical", "ahead"):
                return OFF_DEFAULT
            commits = cmp.get("commits")
            if not isinstance(commits, list):
                raise GitHubUnavailableError("malformed payload: compare commits is not a list")
            if any(self._reverts(self._message(c), merge_sha, slug, pr_number) for c in commits):
                return REVERTED
            if len(commits) < REVERT_PAGE_SIZE:
                return MERGE_OK
        return None

    @staticmethod
    def _expect(shape_ok: bool, what: str) -> None:
        if not shape_ok:
            raise GitHubUnavailableError(f"malformed payload: {what}")

    @staticmethod
    def _message(commit: object) -> str:
        inner = commit.get("commit") if isinstance(commit, dict) else None
        message = inner.get("message") if isinstance(inner, dict) else None
        if not isinstance(message, str):
            raise GitHubUnavailableError("malformed payload: commit without a message")
        return message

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
