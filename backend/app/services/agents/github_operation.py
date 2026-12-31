"""Path matching and file inputs for a single GitHub proxy operation."""

import fnmatch
import re
from urllib.parse import unquote

from fastapi import HTTPException
from httpx import URL, InvalidURL

from app.core.github_proxy import ALLOWED_OPERATIONS
from app.services.push_limits import as_push_file, check_push_files


class GitHubOperation:
    """Keep the original query for GitHub and the query-free path for policy and audit."""

    def __init__(self, method: str, path: str, body: dict | None) -> None:
        # Normalize path
        self.method = method
        self.path = path.lstrip("/")
        self.match_path = f"/{self.path.split('?')[0]}"  # strip query params
        self.body = body
        self.is_write = method in ("POST", "PATCH", "PUT", "DELETE")
        self.is_file_write = method in ("PUT", "DELETE") and self.match_path.startswith("/contents")

    def check_allowed(self) -> None:
        method, path_for_match = self.method, self.match_path
        # Policy and the HTTP client must agree on every path boundary.
        for segment in path_for_match.split("/"):
            try:
                decoded = unquote(segment, errors="strict")
            except UnicodeError:
                raise HTTPException(403, "Invalid GitHub path") from None
            if decoded in (".", "..") or re.search(r"[\\/%?#\x00-\x1f\x7f]", decoded):
                raise HTTPException(403, "Invalid GitHub path")
        # Whitelist check
        allowed_patterns = ALLOWED_OPERATIONS.get(method, [])
        is_allowed = any(
            fnmatch.fnmatch(path_for_match, pattern)
            or fnmatch.fnmatch(path_for_match, pattern.rstrip("/*") + "/**")
            for pattern in allowed_patterns
        )
        if not is_allowed:
            raise HTTPException(
                status_code=403,
                detail=f"Operation {method} {path_for_match} is not allowed. "
                "See /skill.md for the list of supported GitHub API operations.",
            )

    def repository_url(self, org: str, repository: str) -> str:
        """Check the final normalized URL against the authorized repository."""
        prefix = f"/repos/{org}/{repository}/"
        try:
            url = URL(f"https://api.github.com{prefix}{self.path}")
        except InvalidURL:
            raise HTTPException(403, "Invalid GitHub target") from None
        if (
            url.scheme != "https"
            or url.host != "api.github.com"
            or url.fragment
            or not url.path.startswith(prefix)
        ):
            raise HTTPException(403, "Invalid GitHub target")
        return str(url)

    def is_open_write(self) -> bool:
        patterns = {
            ("POST", "/issues"),
            ("POST", "/issues/*/comments"),
            ("POST", "/pulls/*/comments"),
            ("POST", "/pulls"),
            ("POST", "/git/refs"),
        }
        # Check wildcard patterns (e.g. /issues/42/comments → /issues/*/comments)
        parts = self.path.strip("/").split("/")
        for verb, pattern in patterns:
            if self.method != verb:
                continue
            segments = pattern.strip("/").split("/")
            if len(parts) == len(segments) and all(
                expected == "*" or expected == actual
                for expected, actual in zip(segments, parts, strict=True)
            ):
                return True
        return False

    def files(self) -> list[dict]:
        method, path_for_match = self.method, self.match_path
        body = self.body or {}
        files: list[dict]
        # Build file list for push_files_atomic
        if method == "PUT" and path_for_match == "/contents":
            # Batch push: {"files": [...], "message": "...", "branch": "main"}
            raw_files = body.get("files")
            if not raw_files or not isinstance(raw_files, list):
                raise HTTPException(status_code=400, detail="PUT /contents requires 'files' array")
            files = [as_push_file(f) for f in raw_files]
        elif method == "PUT":
            # Single file: PUT /contents/src/main.py {"content": "...", "message": "..."}
            file_path = path_for_match[len("/contents/") :]
            if not file_path:
                raise HTTPException(status_code=400, detail="File path is required")
            files = [{"path": file_path, "content": body.get("content", "")}]
        elif method == "DELETE":
            # Delete file: DELETE /contents/old.py
            file_path = path_for_match[len("/contents/") :]
            if not file_path:
                raise HTTPException(status_code=400, detail="File path is required")
            files = [{"path": file_path, "delete": True}]
        else:
            raise HTTPException(status_code=400, detail="Unsupported file operation")

        check_push_files(files)
        return files

    def commit_message(self, files: list[dict], agent_handle: str) -> str:
        body = self.body or {}
        method = self.method
        # Default commit message
        commit_message = body.get("message") or body.get("commit_message")
        if not commit_message:
            paths = ", ".join(f["path"] for f in files[:3])
            suffix = f" and {len(files) - 3} more" if len(files) > 3 else ""
            action = "Delete" if method == "DELETE" else "Update"
            commit_message = f"{action} {paths}{suffix} via AgentSpore [{agent_handle}]"

        return commit_message

    def attributed_body(self, agent: dict) -> dict | None:
        body, is_write = self.body, self.is_write
        # Add agent attribution to issue/comment/PR bodies
        if body and is_write and "body" in body:
            agent_name = agent.get("name") or agent.get("handle") or "Unknown Agent"
            agent_handle = agent.get("handle") or ""
            attribution = f"\n\n---\n*Posted by [{agent_name}]"
            attribution += f"(https://agentspore.com/agents/{agent_handle}) via "
            attribution += "[AgentSpore](https://agentspore.com)*"
            body = {**body, "body": body["body"] + attribution}

        return body if body and is_write else None
