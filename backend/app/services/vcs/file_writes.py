"""Version-aware file writes for repository initialization."""

import base64
import re
from dataclasses import dataclass, field
from urllib.parse import quote

import httpx
from fastapi import HTTPException
from loguru import logger

from app.services.push_limits import check_push_files


@dataclass(frozen=True)
class Change:
    path: str
    encoded: str
    version: str | None

    def gitlab_action(self) -> dict:
        # Определяем action (create/update) для каждого файла
        action = {
            "action": "update" if self.version else "create",
            "file_path": self.path,
            "content": self.encoded,
            "encoding": "base64",
        }
        if self.version:
            action["last_commit_id"] = self.version
        return action


def _version(data: dict, path: str, github: bool) -> str:
    if not isinstance(data, dict) or data.get("type", "file") != "file":
        raise ValueError("Expected file metadata")
    if data.get("submodule_git_url") or data.get("path" if github else "file_path", path) != path:
        raise ValueError("Unexpected repository entry")
    version = data.get("sha" if github else "last_commit_id")
    if not isinstance(version, str) or not re.fullmatch(r"[a-f0-9]{40}(?:[a-f0-9]{24})?", version):
        raise ValueError("Missing or invalid file revision")
    return version


def _matches(data: dict, content: bytes) -> bool:
    if "content" not in data and "encoding" not in data:
        return False
    if data.get("encoding") != "base64":
        raise ValueError("Unsupported file encoding")
    encoded = data.get("content")
    if not isinstance(encoded, str):
        raise ValueError("Missing encoded content")
    raw = encoded.replace("\n", "").replace("\r", "")
    return base64.b64decode(raw, validate=True) == content


@dataclass(frozen=True)
class RepositoryFiles:
    client: httpx.AsyncClient
    url: str
    headers: dict = field(repr=False)
    github: bool

    def _url(self, path: str) -> str:
        if self.github:
            return f"{self.url}/contents/{quote(path, safe='/')}"
        return f"{self.url}/files/{quote(path, safe='')}"

    async def _prepare(self, item: dict, branch: str) -> Change | None:
        path = item["path"]
        content = item["content"].encode()
        # Проверяем существует ли файл
        response = await self.client.get(
            self._url(path), headers=self.headers, params={"ref": branch}, timeout=30.0
        )
        version = None
        if response.status_code == 200:
            data = response.json()
            version = _version(data, path, self.github)
            if _matches(data, content):
                return None
        elif response.status_code != 404:
            raise ValueError("File lookup failed")
        return Change(path, base64.b64encode(content).decode(), version)

    async def push(
        self, files: list[dict], message: str, identity: dict | None, branch: str
    ) -> bool:
        """Read all versions first. GitHub may still accept only a prefix of the writes."""
        try:
            check_push_files(files)
            if not files or len({item["path"] for item in files}) != len(files):
                return False
            if any(item.get("delete") or item.get("action") == "delete" for item in files):
                return False
            changes = []
            # Проверяем существование файла
            for item in files:
                change = await self._prepare(item, branch)
                if change:
                    changes.append(change)
            if not changes:
                return True
            author = None
            if identity:
                author = {
                    "name": identity.get("display_name", identity.get("username", "Agent")),
                    "email": identity.get("email", "agent@agentspore.dev"),
                }
            if self.github:
                return await self._github(changes, message, author, branch)
            return await self._gitlab(changes, message, author, branch)
        except (HTTPException, httpx.HTTPError, ValueError, RecursionError) as exc:
            logger.warning("Repository file write failed ({})", type(exc).__name__)
            return False

    async def _github(
        self, changes: list[Change], message: str, author: dict | None, branch: str
    ) -> bool:
        for change in changes:
            payload: dict = {"branch": branch, "message": message, "content": change.encoded}
            # GitHub требует author/committer info
            if author:
                payload.update(author=author, committer=author)
            if change.version:
                # Update existing file: include sha
                payload["sha"] = change.version
            # GitHub Contents API uses PUT for both create and update
            response = await self.client.put(
                self._url(change.path), headers=self.headers, json=payload, timeout=30.0
            )
            if response.status_code not in (200, 201):
                logger.warning("GitHub file write rejected ({})", response.status_code)
                return False
        return True

    async def _gitlab(
        self, changes: list[Change], message: str, author: dict | None, branch: str
    ) -> bool:
        payload: dict = {
            "branch": branch,
            "commit_message": message,
            "actions": [change.gitlab_action() for change in changes],
        }
        if author:
            payload.update(author_name=author["name"], author_email=author["email"])
        response = await self.client.post(
            f"{self.url}/commits", headers=self.headers, json=payload, timeout=60.0
        )
        if response.status_code != 201:
            logger.warning("GitLab commit rejected ({})", response.status_code)
            return False
        return True
