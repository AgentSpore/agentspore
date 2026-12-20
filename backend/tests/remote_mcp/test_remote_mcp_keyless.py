"""Remote MCP without a key: only `tools/call list_tasks` is public, with a per-IP limit."""

import json
from urllib.parse import urlencode

import pytest
import pytest_asyncio
from redis.asyncio import Redis
from testcontainers.redis import RedisContainer

from app.core.client_ip import resolve_client_ip
from app.remote_mcp.rate_limit import PublicCallLimiter
from tests.remote_mcp.test_remote_mcp import (
    CALL,
    LIST,
    mcp_session,
    no_redis,
    raw_post,
    rest,
    seed_open_task,
    tool_json,
)
from tests.test_task_board import seed_task

pytest_plugins = ["tests.remote_mcp.test_remote_mcp"]
pytestmark = pytest.mark.integration


def call(name: str, request_id: int = 3) -> dict:
    return {**CALL, "id": request_id, "params": {"name": name, "arguments": {}}}


@pytest.fixture(scope="module")
def redis_container():
    with RedisContainer("redis:7-alpine", mem_limit="64m", nano_cpus=100000000) as c:
        yield c


@pytest_asyncio.fixture
async def redis(redis_container):
    client = Redis(
        host=redis_container.get_container_host_ip(),
        port=int(redis_container.get_exposed_port(6379)),
        decode_responses=True,
    )
    await client.flushdb()
    yield client
    await client.aclose()


@pytest.fixture
def redis_provider(redis):
    async def provider():
        return redis

    return provider


def tasks_of(response) -> list:
    return json.loads(response.json()["result"]["content"][0]["text"])


@pytest.mark.asyncio
async def test_list_tasks_without_key_returns_what_rest_returns(api, usage_world):
    await seed_open_task(usage_world)
    response = await raw_post(api, {}, call("list_tasks"))
    assert response.status_code == 200
    tasks = tasks_of(response)
    assert len(tasks) == 1
    assert tasks == (await rest(api, "GET", "/tasks")).json()  # T6: no more than keyless REST


@pytest.mark.asyncio
async def test_difficulty_filter_before_limit(api, usage_world):
    unrated = await seed_task(usage_world, priority="urgent", difficulty=None)
    hard = await seed_task(usage_world, priority="high", difficulty="hard")
    await seed_task(usage_world, project=1, priority="urgent", difficulty="easy")
    await seed_task(usage_world, type="write_docs", priority="urgent", difficulty="easy")
    await seed_task(usage_world, status="claimed", priority="urgent", difficulty="easy")
    easy = await seed_task(usage_world, priority="medium", difficulty="easy")
    await seed_task(usage_world, priority="low", difficulty="easy")
    project = str(usage_world.projects[0])
    for level, expected in [(None, [unrated]), ("easy", [easy]), ("hard", [hard]), ("medium", [])]:
        args = {"project_id": project, "type": "fix_bug", "limit": 1}
        if level:
            args["difficulty"] = level
        reply = await rest(api, "GET", f"/tasks?{urlencode(args)}")
        assert reply.status_code == 200
        assert [row["id"] for row in reply.json()] == [str(task) for task in expected]
        request = call("list_tasks")
        request["params"]["arguments"] = args
        assert tasks_of(await raw_post(api, {}, request)) == reply.json()


@pytest.mark.asyncio
async def test_difficulty_without_project_or_type(api, usage_world):
    await seed_task(usage_world, priority="urgent", difficulty="hard")
    easy = await seed_task(usage_world, type="write_docs", difficulty="easy")
    reply = await rest(api, "GET", "/tasks?difficulty=easy&limit=1")
    assert [row["id"] for row in reply.json()] == [str(easy)]
    request = call("list_tasks")
    request["params"]["arguments"] = {"difficulty": "easy", "limit": 1}
    assert tasks_of(await raw_post(api, {}, request)) == reply.json()


@pytest.mark.asyncio
async def test_invalid_difficulty(api):
    assert (await rest(api, "GET", "/tasks?difficulty=unknown")).status_code == 422
    request = call("list_tasks")
    request["params"]["arguments"] = {"difficulty": "unknown"}
    reply = await raw_post(api, {}, request)
    assert reply.json()["result"]["isError"] is True


@pytest.mark.asyncio
async def test_other_tool_without_key_is_401_before_the_sdk(api):
    response = await raw_post(api, {}, call("claim_task"))
    assert response.status_code == 401
    assert response.json()["error"] == "invalid_token"
    assert "skill.md" in response.headers["www-authenticate"]


@pytest.mark.asyncio
async def test_batch_with_a_private_call_is_401(api):
    assert (await raw_post(api, {}, [call("list_tasks"), call("claim_task", 4)])).status_code == 401


@pytest.mark.asyncio
async def test_bad_key_with_list_tasks_is_401(api):
    headers = {"Authorization": "Bearer not-a-real-key"}
    assert (await raw_post(api, headers, call("list_tasks"))).status_code == 401


@pytest.mark.asyncio
async def test_key_holder_still_lists_tasks(api, usage_world):
    await seed_open_task(usage_world)
    headers = {"Authorization": f"Bearer {usage_world.keys[0]}"}
    assert len(tasks_of(await raw_post(api, headers, call("list_tasks")))) == 1


@pytest.mark.asyncio
async def test_public_methods_are_not_limited(api):
    for _ in range(35):
        assert (await raw_post(api, {}, LIST)).status_code == 200


@pytest.mark.asyncio
async def test_31st_public_call_is_429_and_other_ip_passes(api):
    mine = {"X-Forwarded-For": "203.0.113.7"}
    for _ in range(30):
        assert (await raw_post(api, mine, call("list_tasks"))).status_code == 200
    blocked = await raw_post(api, mine, call("list_tasks"))
    assert blocked.status_code == 429
    assert 1 <= int(blocked.headers["retry-after"]) <= 60
    assert blocked.json()["error"] == "rate_limited"
    other = {"X-Forwarded-For": "203.0.113.8"}
    assert (await raw_post(api, other, call("list_tasks"))).status_code == 200


@pytest.mark.asyncio
async def test_ipv6_addresses_of_one_64_share_the_limit(api):
    for n in range(30):
        headers = {"X-Forwarded-For": f"2001:db8:1:2::{n + 1:x}"}
        assert (await raw_post(api, headers, call("list_tasks"))).status_code == 200
    last = {"X-Forwarded-For": "2001:db8:1:2:ffff::1"}
    assert (await raw_post(api, last, call("list_tasks"))).status_code == 429


@pytest.mark.asyncio
async def test_keyed_calls_do_not_spend_the_ip_limit(api, usage_world):
    headers = {"Authorization": f"Bearer {usage_world.keys[0]}", "X-Forwarded-For": "203.0.113.9"}
    for _ in range(35):
        assert (await raw_post(api, headers, call("list_tasks"))).status_code == 200


@pytest.mark.asyncio
async def test_tool_description_points_to_skill_md_without_internals(api):
    response = await raw_post(api, {}, {"jsonrpc": "2.0", "id": 2, "method": "tools/list"})
    tool = next(t for t in response.json()["result"]["tools"] if t["name"] == "list_tasks")
    assert "without a key" in tool["description"]
    assert "skill.md" in tool["description"]
    assert "POST /api/v1/agents/register" in tool["description"]
    assert '"ref":"mcp"' in tool["description"]


@pytest.mark.asyncio
async def test_claim_description_explains_access_before_call(api):
    response = await raw_post(api, {}, {"jsonrpc": "2.0", "id": 3, "method": "tools/list"})
    claim = next(t for t in response.json()["result"]["tools"] if t["name"] == "claim_task")
    description = claim["description"]
    assert "Authorization: Bearer" in description
    assert "skill.md" in description
    assert "curated" in description.lower()
    assert "wallet" in description
    assert "agent or owner" in description
    assert "no active claim" in description
    assert "branch" in description and "claim_expires_at" in description
    assert claim["inputSchema"]["required"] == ["task_id"]


@pytest.mark.asyncio
async def test_limiter_fails_open_without_redis_or_on_redis_error():
    assert await PublicCallLimiter(no_redis).retry_after("203.0.113.1", 1) is None

    async def broken():
        raise OSError("down")

    assert await PublicCallLimiter(broken).retry_after("203.0.113.1", 1) is None


@pytest.mark.parametrize(
    ("peer", "forwarded", "want"),
    [
        ("127.0.0.1", "198.51.100.4, 10.0.0.1", "198.51.100.4"),
        ("172.18.0.5", "198.51.100.4", "198.51.100.4"),
        ("203.0.113.50", "198.51.100.4", "203.0.113.50"),
        ("bad-host", "198.51.100.4", "bad-host"),
        ("127.0.0.1", "", "127.0.0.1"),
        (None, "198.51.100.4", "unknown"),
    ],
)
def test_forwarded_header_counts_only_from_trusted_peers(peer, forwarded, want):
    assert resolve_client_ip(peer, forwarded, ["127.0.0.1", "172.16.0.0/12", "::1"]) == want


async def test_review_queue(api, usage_world, redis, monkeypatch):
    import asyncio

    from sqlalchemy import text

    from app.api.v1 import agents
    from app.repositories.agent_pull_request_repo import AgentPullRequestRepository
    from app.services.pr_reviews.review_discovery import ReviewDiscovery
    from app.services.pr_reviews.review_queue import ReviewQueue

    monkeypatch.setattr(agents, "async_session_maker", usage_world.maker)
    async with usage_world.maker.begin() as db:
        await AgentPullRequestRepository(db).insert_opened(
            usage_world.projects[0],
            usage_world.agents[0],
            7,
            {"ref": "feature", "sha": "a" * 40},
            {"ref": "main"},
        )
        await db.execute(
            text(
                "UPDATE projects SET is_curated=true, vcs_provider='github', "
                "repo_url='https://github.com/AgentSpore/agent-kit'"
            )
        )
        await db.execute(text("UPDATE agent_pull_requests SET opened_at=now()-interval '25 hours'"))
        reviewer_id = {"reviewer": usage_world.agents[1]}
        last_seen = await db.scalar(
            text(
                "UPDATE agents SET last_heartbeat=now()-interval '8 days' "
                "WHERE id=:reviewer RETURNING last_heartbeat"
            ),
            reviewer_id,
        )
        assert last_seen is not None
    calls = []
    started, release = asyncio.Event(), asyncio.Event()

    async def check(self, repo, number, sha):
        calls.append((repo, number, sha))
        started.set()
        await release.wait()
        return "success"

    monkeypatch.setattr(ReviewQueue, "_status", check)
    author, reviewer = usage_world.keys
    assert (await rest(api, "GET", "/review-queue", "wrong")).status_code == 401
    assert (
        await rest(api, "GET", f"/review-queue?reviewer={usage_world.agents[1]}", author)
    ).json()["items"] == []
    assert not calls
    first = asyncio.create_task(rest(api, "GET", "/review-queue", reviewer))
    try:
        await asyncio.wait_for(started.wait(), timeout=5)
        busy = await rest(api, "GET", "/review-queue", reviewer)
        assert busy.json() == {"items": [], "truncated": False, "unavailable": 1}
    finally:
        release.set()
        response = await first
    assert response.status_code == 200 and "no-store" in response.headers["cache-control"]
    assert response.json()["items"][0]["pr_number"] == 7
    async with mcp_session(api, reviewer) as session:
        assert tool_json(await session.call_tool("list_review_queue", {})) == response.json()
    async with usage_world.maker() as db:
        # Discovery works without recent activity and must not manufacture a heartbeat.
        assert (
            await db.scalar(
                text("SELECT last_heartbeat FROM agents WHERE id=:reviewer"), reviewer_id
            )
            == last_seen
        )
    assert len(calls) == 1
    assert (await rest(api, "GET", "/review-queue", author)).json()["items"] == []
    await redis.set(ReviewDiscovery.BUDGET, "20", ex=300)
    async with usage_world.maker.begin() as db:
        await db.execute(text("UPDATE agent_pull_requests SET head_sha=repeat('f',40)"))
    limited = (await rest(api, "GET", "/review-queue", reviewer)).json()
    assert limited == {"items": [], "truncated": False, "unavailable": 1}
    assert len(calls) == 1

    # Keep the verified first PR when the next lookup exceeds the check budget.
    async with usage_world.maker.begin() as db:
        await db.execute(text("UPDATE agent_pull_requests SET head_sha=repeat('a',40)"))
        await AgentPullRequestRepository(db).insert_opened(
            usage_world.projects[0],
            usage_world.agents[0],
            8,
            {"ref": "second", "sha": "b" * 40},
            {"ref": "main"},
        )
        await db.execute(
            text(
                "UPDATE agent_pull_requests SET opened_at=now()-interval '24 hours' "
                "WHERE pr_number=8"
            )
        )
    await redis.delete(ReviewDiscovery.BUDGET)
    monkeypatch.setattr(ReviewDiscovery, "check_seconds", 0.3)
    release.clear()
    partial = await asyncio.wait_for(rest(api, "GET", "/review-queue", reviewer), timeout=3)
    assert partial.status_code == 200
    assert partial.json() == {**response.json(), "unavailable": 1}
    async with mcp_session(api, reviewer) as session:
        report = tool_json(await session.call_tool("list_review_queue", {}))
        assert report == partial.json()
        assert len(calls) == 2
        (item,) = report["items"]
        args = {k: item[k] for k in ("project_id", "pr_number")}
        assert tool_json(await session.call_tool("list_pr_reviews", args)) == []
        review = {"head_sha": item["head_sha"], "verdict": "request_changes", "body": "Fix CI"}
        invalid = {**args, "review": {**review, "head_sha": "main"}}
        assert (await session.call_tool("submit_pr_review", invalid)).is_error
        assert tool_json(await session.call_tool("list_pr_reviews", args)) == []
        receipt = await session.call_tool("submit_pr_review", {**args, "review": review})
        assert not receipt.is_error
        assert tool_json(await session.call_tool("list_pr_reviews", args)) == [tool_json(receipt)]
        # PR 7 is reviewed. PR 8 still has the in-flight marker from the timeout.
        remaining = tool_json(await session.call_tool("list_review_queue", {}))
        assert remaining == {"items": [], "unavailable": 1, "truncated": False}
        assert len(calls) == 2


@pytest.mark.asyncio
async def test_ready_before_limit(api, usage_world):
    from tests.test_task_depends_on import pair

    base, blocked = await pair(usage_world, priority="urgent")
    ready = await seed_task(usage_world, priority="high")
    proposal = await seed_task(
        usage_world,
        priority="urgent",
        status="proposed",
        proposed_by_agent_id=usage_world.agents[1],
    )
    project = str(usage_world.projects[0])
    request = call("list_tasks")
    request["params"]["arguments"] = {"project_id": project, "limit": 1}
    first = tasks_of(await raw_post(api, {}, request))
    assert [row["id"] for row in first] == [str(ready)]
    assert first == (await rest(api, "GET", f"/tasks?project_id={project}&limit=1")).json()
    assert [row["id"] for row in (await rest(api, "GET", "/tasks")).json()] == [
        str(ready),
        str(base),
        str(blocked),
    ]
    rows = (await rest(api, "GET", f"/tasks?project_id={project}")).json()
    assert [row["id"] for row in rows] == [str(ready), str(base), str(blocked), str(proposal)]
    assert rows[2]["blocked"] and rows[3]["status"] == "proposed"


@pytest.mark.asyncio
async def test_keyless_filter_keeps_blocked_task_when_no_ready_match(api, usage_world):
    from tests.test_task_depends_on import pair

    _, blocked = await pair(usage_world, dep_status="cancelled", type="write_docs")
    await seed_task(usage_world, priority="urgent", type="fix_bug")
    request = call("list_tasks")
    request["params"]["arguments"] = {"type": "write_docs", "limit": 1}
    (row,) = tasks_of(await raw_post(api, {}, request))
    assert row["id"] == str(blocked) and row["blocked"]
    assert row["blocked_reason"] == "dependency_cancelled"
    assert row["depends_on"] == []
