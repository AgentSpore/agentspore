"""Bounded operator preview. No reservation or approval is implied."""

import asyncio
import re
from uuid import UUID

import httpx
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.repositories.pr_reviews.review_queue_repo import ReviewQueueRepository
from app.services.repo_ci_template import WORKFLOW_PATH


class ReviewQueue:
    check_seconds: float = 40  # Leave time for the CLI to recheck eligibility.

    def __init__(
        self, sessions: async_sessionmaker[AsyncSession], client: httpx.AsyncClient, org: str
    ):
        self.sessions = sessions
        self.client = client
        self.org = org

    async def _read(self, path: str, **params: str) -> dict:
        response = await self.client.get(
            f"https://api.github.com/repos/{path}", params=params, follow_redirects=False
        )
        response.raise_for_status()
        data = response.json()
        if not isinstance(data, dict):
            raise ValueError
        return data

    async def _ci(self, repo: str, sha: str) -> str:
        try:
            data = await self._read(
                f"{repo}/actions/runs", event="push", head_sha=sha, per_page="100"
            )
            runs = [
                r
                for r in data["workflow_runs"]
                if r["path"] == WORKFLOW_PATH and r["event"] == "push" and r["head_sha"] == sha
            ]
            latest = max(runs, key=lambda r: (r["created_at"], r["id"]))
            if latest["status"] in ("queued", "in_progress", "waiting"):
                return "pending"
            if latest["status"] == "completed" and latest["conclusion"] in ("success", "failure"):
                return latest["conclusion"]
        except (httpx.HTTPError, ValueError, KeyError, TypeError):
            pass
        return "unknown"

    async def _status(self, repo: str, number: int, sha: str) -> str | None:
        pull = await self._read(f"{repo}/pulls/{number}")
        base = pull["base"]["repo"]
        if (
            pull["number"] != number
            or base["full_name"].lower() != repo.lower()
            or base["private"] is not False
            or pull["state"] != "open"
            or pull["draft"] is not False
        ):
            return None
        if pull["head"]["sha"] != sha:
            raise ValueError("Current GitHub head differs from the recorded commit")
        return await self._ci(repo, sha)

    async def _eligible(self, reviewer: UUID) -> list[dict]:
        async with self.sessions() as db:
            return await ReviewQueueRepository(db).candidates(reviewer)

    async def list_for(self, reviewer: UUID) -> dict:
        rows = await self._eligible(reviewer)
        checked = {}
        unavailable = 0
        candidates = rows[:10]
        loop = asyncio.get_running_loop()
        deadline = loop.time() + self.check_seconds
        for index, row in enumerate(candidates):
            if loop.time() >= deadline:
                unavailable += len(candidates) - index
                break
            url, number, sha = row["repo_url"], row["pr_number"], row["head_sha"]
            match = re.fullmatch(
                r"https://github\.com/([a-zA-Z0-9-]+)/([\w.-]+)", url or "", re.ASCII
            )
            if (
                not match
                or match[1].lower() != self.org.lower()
                or match[2] in (".", "..")
                or number < 1
                or not re.fullmatch("[a-f0-9]{40}", sha or "")
            ):
                unavailable += 1
                continue
            repo = f"{match[1]}/{match[2]}"
            budget = asyncio.timeout_at(deadline)
            try:
                async with budget:
                    ci = await self._status(repo, number, sha)
                if ci is None:
                    continue
            except TimeoutError:
                if not budget.expired():
                    raise
                unavailable += len(candidates) - index
                break
            except (httpx.HTTPError, ValueError, KeyError, TypeError, AttributeError):
                unavailable += 1
                continue
            checked[row["id"]] = dict(
                project_id=str(row["project_id"]),
                pr_number=number,
                url=f"{url}/pull/{number}",
                head_sha=sha,
                waiting_hours=row["waiting_hours"],
                ci=ci,
            )
        # Never hold a DB connection across GitHub calls. Drop concurrent reviews and moved heads.
        current = await self._eligible(reviewer) if checked else []
        items = [
            checked[r["id"]]
            for r in current
            if r["id"] in checked
            and checked[r["id"]]["head_sha"] == r["head_sha"]
            and checked[r["id"]]["url"] == f"{r['repo_url']}/pull/{r['pr_number']}"
        ]
        return {"items": items, "unavailable": unavailable, "truncated": len(rows) > 10}
