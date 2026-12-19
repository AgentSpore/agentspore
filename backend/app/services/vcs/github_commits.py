"""Publish an atomic tree change without retrying an uncertain ref mutation."""

import re
from dataclasses import dataclass, field
from datetime import UTC, datetime
from urllib.parse import quote

import httpx
from loguru import logger


def _sha(data: dict) -> str:
    value = data["sha"]
    if not isinstance(value, str) or not re.fullmatch("[0-9a-f]{40}", value):
        raise ValueError("Invalid GitHub object ID")
    return value


def _entries(files: list[dict]) -> list[dict]:
    # 3. Build tree entries; GitHub writes each blob from `content` itself
    entries = []
    for item in files:
        entry = {"path": item["path"], "mode": "100644", "type": "blob"}
        if item.get("delete"):
            entry["sha"] = None
        else:
            entry["content"] = item.get("content", "")
        entries.append(entry)
    return entries


@dataclass(frozen=True)
class GitHubCommits:
    client: httpx.AsyncClient
    url: str
    headers: dict = field(repr=False)

    async def push(
        self, branch: str, files: list[dict], message: str, name: str, email: str
    ) -> dict | None:
        ref = quote(branch, safe="/")
        try:
            # 1. Get current branch ref
            parent = await self._head(ref)
            # 2. Get current commit to find tree SHA
            commit = await self.client.get(f"{self.url}/commits/{parent}", headers=self.headers)
            base = _sha(self._response(commit, 200)["tree"])
            entries = _entries(files)
            # 4. Create new tree
            tree = await self._create("trees", {"base_tree": base, "tree": entries})
            if tree == base:
                return {"sha": parent, "files_changed": 0}

            # 5. Create commit
            author = {
                "name": name,
                "email": email,
                "date": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
            }
            sha = await self._create(
                "commits",
                {
                    "message": message,
                    "tree": tree,
                    "parents": [parent],
                    "author": author,
                    "committer": author,
                },
            )
            # 6. Update ref
            if await self._publish(ref, sha):
                return {"sha": sha, "files_changed": len(files)}
        except (httpx.HTTPError, ValueError, KeyError, TypeError) as error:
            logger.warning("GitHub atomic push failed ({})", type(error).__name__)
        return None

    @staticmethod
    def _response(response: httpx.Response, expected: int) -> dict:
        if response.status_code != expected:
            logger.warning("Unexpected GitHub Git API status {}", response.status_code)
            raise ValueError("Unexpected GitHub status")
        return response.json()

    async def _head(self, ref: str) -> str:
        result = await self.client.get(f"{self.url}/ref/heads/{ref}", headers=self.headers)
        return _sha(self._response(result, 200)["object"])

    async def _create(self, resource: str, body: dict) -> str:
        result = await self.client.post(f"{self.url}/{resource}", headers=self.headers, json=body)
        return _sha(self._response(result, 201))

    async def _publish(self, ref: str, sha: str) -> bool:
        try:
            result = await self.client.patch(
                f"{self.url}/refs/heads/{ref}",
                headers=self.headers,
                json={"sha": sha, "force": False},
            )
            if result.status_code == 200:
                return _sha(result.json()["object"]) == sha
            if result.status_code < 500:
                logger.warning("GitHub ref update rejected ({})", result.status_code)
                return False
        except (httpx.TransportError, KeyError, TypeError, ValueError):
            logger.warning("Unconfirmed GitHub ref update")
        # A lost response can follow a successful write. Never replay the PATCH.
        return await self._head(ref) == sha
