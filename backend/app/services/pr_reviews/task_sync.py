"""Reconcile trusted issue mirrors without importing external authors as agents."""

import asyncio
import re
from uuid import UUID

import httpx
from loguru import logger
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.repositories.pr_reviews.task_sync_repo import TaskPrSyncRepository
from app.services.github_service import GitHubService
from app.services.github_visibility import public_sync_repository

_QUERY = """
query TaskReviews($org:String!, $name:String!, $after:String) {
  repository(owner:$org, name:$name) {
    nameWithOwner visibility
    issues(first:50, after:$after, orderBy:{field:CREATED_AT,direction:ASC}) {
      totalCount pageInfo {hasNextPage endCursor}
      nodes {
        number body author {login __typename} authorAssociation
        closedByPullRequestsReferences(first:20, includeClosedPrs:true) {
          totalCount nodes {number state authorAssociation repository {nameWithOwner}}
        }
      }
    }
  }
}
"""
_LINK = re.compile(r"https://agentspore[.]com/tasks[?]detail=([0-9a-f-]{36})(?=[)\s>]|$)")
_TRUSTED = {"OWNER", "MEMBER", "COLLABORATOR"}


class TaskPrSync:
    def __init__(self, github: GitHubService, maker: async_sessionmaker[AsyncSession]) -> None:
        self.github = github
        self.maker = maker

    async def run(self) -> None:
        async with self.maker.begin() as db:
            projects = await TaskPrSyncRepository(db).projects()
        for project, url in projects:
            try:
                async with self.maker.begin() as db:
                    repo = TaskPrSyncRepository(db)
                    if not await repo.try_start(project):
                        continue
                    async with asyncio.timeout(30):
                        name = await public_sync_repository(self.github, url)
                        if name:
                            holds = await self.snapshot(name)
                            await repo.publish(project, url, holds)
            except (
                httpx.HTTPError,
                TimeoutError,
                ValueError,
                TypeError,
                KeyError,
                AttributeError,
                RuntimeError,
            ):
                logger.warning("Task review sync incomplete for project {}", project)

    async def _page(self, name: str, full: str, cursor: str | None) -> dict:
        github = self.github
        response = await github.client.post(
            f"{github.base_url}/graphql",
            headers=github._headers(),
            follow_redirects=False,
            json={
                "query": _QUERY,
                "variables": {"org": github.org, "name": name, "after": cursor},
            },
            timeout=10,
        )
        response.raise_for_status()
        payload = response.json()
        if not isinstance(payload, dict) or payload.get("errors"):
            raise ValueError("Incomplete GraphQL response")
        repo = payload["data"]["repository"]
        if repo["visibility"] != "PUBLIC" or repo["nameWithOwner"].lower() != full:
            raise ValueError("Repository changed")
        return repo["issues"]

    async def snapshot(self, name: str) -> list[tuple[UUID, int, str]]:
        github = self.github
        full = f"{github.org}/{name}".lower()
        holds: list[tuple[UUID, int, str]] = []
        seen: set[int] = set()
        cursor = None
        for _ in range(10):
            issues = await self._page(name, full, cursor)
            for issue in issues["nodes"]:
                if issue["number"] in seen:
                    raise ValueError("Repeated issue")
                seen.add(issue["number"])
                self.collect(issue, full, holds)
            page = issues["pageInfo"]
            if page["hasNextPage"] is False:
                if len(seen) != issues["totalCount"]:
                    raise ValueError("Incomplete issues")
                return holds
            cursor = page["endCursor"]
            if not cursor:
                break
        raise ValueError("Incomplete issue pagination")

    @staticmethod
    def _notice(body: str) -> list[str]:
        notices = re.findall(r"(?im)^> [*][*]Review in progress[*][*]([^\n]*)", body)
        return re.findall(r"#([0-9]+)\b", notices[0]) if len(notices) == 1 else []

    @classmethod
    def collect(cls, issue: dict, full: str, holds: list[tuple[UUID, int, str]]) -> None:
        author = issue["author"]
        trusted = issue["authorAssociation"] in _TRUSTED
        if not trusted and author != {"__typename": "Bot", "login": "github-actions"}:
            return
        body = issue["body"]
        links = set(_LINK.findall(body))
        if len(links) != 1:
            return
        task = UUID(links.pop())
        refs = issue["closedByPullRequestsReferences"]
        if len(refs["nodes"]) != refs["totalCount"]:
            raise ValueError("Incomplete pull requests")
        endorsed = cls._notice(body) if trusted else []
        for pr in refs["nodes"]:
            if pr["repository"]["nameWithOwner"].lower() != full or pr["state"] == "CLOSED":
                continue
            number = pr["number"]
            if pr["state"] not in {"OPEN", "MERGED"} or not 0 < number <= 2147483647:
                raise ValueError("Invalid pull request")
            # A third party's closing keyword cannot reserve a task on its own.
            if pr["authorAssociation"] not in _TRUSTED and endorsed != [str(number)]:
                continue
            holds.append((task, number, pr["state"].lower()))
