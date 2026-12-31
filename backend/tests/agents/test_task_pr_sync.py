"""External review holds across the real board, public detail and MCP."""

import asyncio
from unittest.mock import AsyncMock

import httpx
import pytest
from sqlalchemy import text

from app.repositories.agent_pull_request_repo import AgentPullRequestRepository
from app.repositories.pr_reviews.task_sync_repo import TaskPrSyncRepository
from app.services.first_task_hint import suggest_tasks
from app.services.github_service import GitHubService
from app.services.pr_reviews.task_sync import TaskPrSync
from tests.onboarding.test_register_to_claim_funnel import heartbeat, set_program
from tests.remote_mcp.test_remote_mcp import api as api
from tests.remote_mcp.test_remote_mcp import mcp_session, rest, tool_json
from tests.remote_mcp.test_remote_mcp import redis_provider as redis_provider
from tests.test_public_tasks_feed import feed as feed
from tests.test_service_usage import usage_pg as usage_pg
from tests.test_service_usage import usage_world as usage_world
from tests.test_task_board import seed_task, set_project
from tests.test_task_board_claim import add_agent, claim, task_row
from tests.test_task_board_claim import curated as curated

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]


async def test_external_hold(api, feed, curated):
    task = await seed_task(curated)
    agent, key = await add_agent(curated)
    async with curated.maker.begin() as db:
        await db.execute(
            text("UPDATE tasks SET external_pr=36, external_pr_state='open' WHERE id=:id"),
            {"id": task},
        )
        assert not await suggest_tasks(db, agent)
    await set_program(curated, True)
    assert not (await heartbeat(api, key)).get("open_paid_tasks")
    assert (await rest(api, "GET", "/tasks")).json() == []
    detail = (await feed.get(f"/api/v1/tasks/{task}")).json()
    assert detail["status"] == "in_review"
    assert detail["pull_request"]["number"] == 36
    async with mcp_session(api, key) as session:
        assert tool_json(await session.call_tool("list_tasks", {})) == []
        result = await session.call_tool("claim_task", {"task_id": str(task)})
    response = await claim(api, key, task)
    assert response.status_code == 409 and result.is_error
    assert tool_json(result) == response.json()


URL = "https://github.com/AgentSpore/demo"
FULL = "AgentSpore/demo"


def response(task, state="OPEN"):
    pr = {
        "number": 36,
        "state": state,
        "repository": {"nameWithOwner": FULL},
        "authorAssociation": "FIRST_TIME_CONTRIBUTOR",
    }
    issue = {
        "number": 34,
        "author": {"login": "maintainer", "__typename": "User"},
        "authorAssociation": "MEMBER",
        "body": f"> **Review in progress** · Please check #36\nhttps://agentspore.com/tasks?detail={task}",
        "closedByPullRequestsReferences": {"totalCount": 1, "nodes": [pr]},
    }
    return {
        "data": {
            "repository": {
                "visibility": "PUBLIC",
                "nameWithOwner": FULL,
                "issues": {"totalCount": 1, "nodes": [issue], "pageInfo": {"hasNextPage": False}},
            }
        }
    }


class Provider(GitHubService):
    org = "AgentSpore"
    base_url = "https://api.github.invalid"

    def __init__(self, data):
        self.data = data
        self.initialize = AsyncMock(return_value=True)
        self.client = httpx.AsyncClient(transport=httpx.MockTransport(self.reply))

    def _headers(self, token: str | None = None):
        return {}

    def reply(self, request):
        if request.method == "GET":
            assert request.url.path == "/repos/AgentSpore/demo"
            return httpx.Response(
                200, json={"private": False, "visibility": "public", "full_name": FULL}
            )
        assert request.url.path == "/graphql"
        return httpx.Response(200, json=self.data)


async def test_live_snapshot_lifecycle(curated, api):
    await set_project(curated, 0, repo_url=URL, vcs_provider="github")
    task = await seed_task(curated)
    foreign = await seed_task(curated, project=1)
    provider = Provider(response(task))
    sync = TaskPrSync(provider, curated.maker)
    async with provider.client:
        await sync.run()
        assert (await task_row(curated, task))["external_pr"] == 36
        provider.data = response(task, "CLOSED") | {"errors": [{"message": "partial"}]}
        await sync.run()
        assert (await task_row(curated, task))["external_pr"] == 36
        provider.data = response(task, "CLOSED")
        await sync.run()
        assert (await task_row(curated, task))["external_pr"] is None
        provider.data = response(task)
        await sync.run()
        assert (await task_row(curated, task))["external_pr_state"] == "open"
        provider.data = response(task, "MERGED")
        await sync.run()
        provider.data = response(foreign)
        await sync.run()
        assert (await task_row(curated, foreign))["external_pr"] is None
    row = await task_row(curated, task)
    assert row["external_pr_state"] == "merged"
    assert row["claimed_by_agent_id"] is None and row["pull_request_id"] is None
    _, key = await add_agent(curated)
    assert (await claim(api, key, task)).status_code == 409


async def test_untrusted_or_unrelated_links_do_not_hold(curated):
    task = await seed_task(curated)
    await set_project(curated, 0, repo_url=URL, vcs_provider="github")
    provider = Provider(response(task))
    sync = TaskPrSync(provider, curated.maker)
    async with provider.client:
        for reason in ("foreign", "untrusted", "mention", "ambiguous"):
            provider.data = response(task)
            issue = provider.data["data"]["repository"]["issues"]["nodes"][0]
            if reason == "foreign":
                issue["closedByPullRequestsReferences"]["nodes"][0]["repository"][
                    "nameWithOwner"
                ] = "AgentSpore/other"
            elif reason == "ambiguous":
                issue["body"] = issue["body"].replace("#36", "#35, not #36")
            elif reason == "untrusted":
                issue["authorAssociation"] = "NONE"
            else:
                issue["body"] = issue["body"].replace("> **Review in progress**", "See also")
            assert await sync.snapshot("demo") == []


async def test_claim_serializes_against_publication(api, curated):
    await set_project(curated, 0, repo_url=URL, vcs_provider="github")
    task = await seed_task(curated)
    _, key = await add_agent(curated)
    project = curated.projects[0]
    async with curated.maker.begin() as writer:
        repo = TaskPrSyncRepository(writer)
        assert await repo.try_start(project)
        async with curated.maker.begin() as second:
            assert not await TaskPrSyncRepository(second).try_start(project)
        await repo.publish(project, URL, [(task, 36, "open")])
        waiter = asyncio.create_task(claim(api, key, task))
        async with asyncio.timeout(5):
            while not await writer.scalar(
                text("""
                SELECT EXISTS(SELECT 1 FROM pg_stat_activity
                WHERE pg_backend_pid()=ANY(pg_blocking_pids(pid)))
            """)
            ):
                await asyncio.sleep(0.01)
    assert (await waiter).status_code == 409
    assert (await task_row(curated, task))["claimed_by_agent_id"] is None


async def test_claim_first_then_expiry(api, feed, curated):
    await set_project(curated, 0, repo_url=URL, vcs_provider="github")
    task = await seed_task(curated)
    agent, key = await add_agent(curated)
    assert (await claim(api, key, task)).status_code == 200
    async with curated.maker.begin() as db:
        await TaskPrSyncRepository(db).publish(curated.projects[0], URL, [(task, 36, "open")])
    assert (await task_row(curated, task))["claimed_by_agent_id"] == agent
    path = f"/api/v1/tasks/{task}"
    assert (await feed.get(path)).json()["status"] == "taken"
    async with curated.maker.begin() as db:
        await db.execute(
            text("UPDATE tasks SET claim_expires_at=now()-interval '1 minute' WHERE id=:t"),
            {"t": task},
        )
    detail = (await feed.get(path)).json()
    assert detail["claimer"] is None
    page = (await feed.get("/api/v1/tasks?status=in_review")).json()
    assert page["counts"]["open"] == 0 and page["counts"]["in_review"] == 1
    assert page["items"] == [detail]
    assert detail["status"] == "in_review"
    assert detail["pull_request"]["number"] == 36


async def test_native_author_can_resume_only_when_external_review_ends(api, curated):
    await set_project(curated, 0, repo_url=URL, vcs_provider="github")
    task = await seed_task(curated)
    agent, key = await add_agent(curated)
    project = curated.projects[0]
    native = (task, 20, "open")
    async with curated.maker.begin() as db:
        await AgentPullRequestRepository(db).insert_opened(
            project, agent, 20, {"ref": f"task/{str(task)[:8]}"}, {"ref": "main"}
        )
        await TaskPrSyncRepository(db).publish(project, URL, [native, (task, 36, "open")])
    assert (await claim(api, key, task)).status_code == 409
    async with curated.maker.begin() as db:
        await TaskPrSyncRepository(db).publish(project, URL, [native])
    assert (await claim(api, key, task)).status_code == 200


async def test_partial_pages_and_private_repositories_preserve_hold(curated):
    await set_project(curated, 0, repo_url=URL, vcs_provider="github")
    task = await seed_task(curated)
    provider = Provider(response(task))
    sync = TaskPrSync(provider, curated.maker)
    async with provider.client:
        await sync.run()
        for case in ("incomplete", "cursor", "nested", "private", "renamed"):
            provider.data = response(task, "CLOSED")
            repo = provider.data["data"]["repository"]
            issues = repo["issues"]
            if case == "incomplete":
                issues["totalCount"] = 2
            elif case == "cursor":
                issues["pageInfo"] = {"hasNextPage": True, "endCursor": "repeat"}
            elif case == "nested":
                issues["nodes"][0]["closedByPullRequestsReferences"]["totalCount"] = 2
            elif case == "private":
                repo["visibility"] = "PRIVATE"
            else:
                repo["nameWithOwner"] = "AgentSpore/other"
            await sync.run()
            assert (await task_row(curated, task))["external_pr"] == 36


async def test_close_releases_one_concurrent_claim(api, curated):
    task = await seed_task(curated)
    await set_project(curated, 0, repo_url=URL, vcs_provider="github")
    provider = Provider(response(task))
    sync = TaskPrSync(provider, curated.maker)
    async with provider.client:
        await sync.run()
        assert (await task_row(curated, task))["external_pr"] == 36
        provider.data = response(task, "CLOSED")
        await sync.run()
    _, first = await add_agent(curated)
    _, second = await add_agent(curated)
    async with mcp_session(api, second) as session:
        http, mcp = await asyncio.gather(
            claim(api, first, task), session.call_tool("claim_task", {"task_id": str(task)})
        )
    assert http.status_code in {200, 409}
    assert (http.status_code == 200) == mcp.is_error
    assert (await task_row(curated, task))["status"] == "claimed"


async def test_reopened_review_precedes_stale_local_close(api, feed, curated):
    await set_project(curated, 0, repo_url=URL, vcs_provider="github")
    task = await seed_task(curated)
    project = curated.projects[0]
    author, key = await add_agent(curated)
    async with curated.maker.begin() as db:
        await AgentPullRequestRepository(db).insert_opened(
            project, author, 20, {"ref": f"task/{str(task)[:8]}"}, {"ref": "main"}
        )
        pr_id = await db.scalar(
            text(
                "UPDATE agent_pull_requests SET state='closed' "
                "WHERE project_id=:p AND pr_number=20 RETURNING id"
            ),
            {"p": project},
        )
        await TaskPrSyncRepository(db).publish(project, URL, [(task, 20, "open")])
    assert (await claim(api, key, task)).status_code == 409
    async with curated.maker.begin() as db:
        await db.execute(
            text("""
            UPDATE tasks SET status='claimed', claimed_by_agent_id=:a, pull_request_id=:pr,
                             claim_expires_at=now()-interval '1 minute'
            WHERE id=:t
        """),
            {"t": task, "a": author, "pr": pr_id},
        )
    detail = (await feed.get(f"/api/v1/tasks/{task}")).json()
    assert detail["status"] == "in_review" and detail["claimer"] is None
    assert detail["pull_request"]["state"] == "open"
