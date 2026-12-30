"""Operator queue against real PR rows and a synthetic public GitHub API."""

import asyncio

import httpx
import pytest
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

from app.cli.review_queue import main
from app.services.pr_reviews.review_queue import ReviewQueue
from tests.pr_reviews.test_merge_gate import OLD, approve
from tests.pr_reviews.test_merge_gate import pr as pr
from tests.pr_reviews.test_merge_gate import usage_pg as usage_pg
from tests.pr_reviews.test_merge_gate import usage_world as usage_world
from tests.pr_reviews.test_merge_gate import world as world

pytestmark = pytest.mark.integration
REPO = "synthetic-org/merge-gate-repo"


@pytest.fixture
async def queue(world, pr):  # noqa: F811
    async with world.maker.begin() as db:
        await db.execute(text("UPDATE projects SET is_curated=true"))
        await db.execute(text("UPDATE agent_pull_requests SET opened_at=now()-interval '25 hours'"))
    pull = dict(
        number=7,
        state="open",
        draft=False,
        head={"sha": OLD},
        base={"repo": {"full_name": REPO, "private": False}},
    )
    calls = []

    def github(req):
        calls.append(req.url.path)
        assert req.url.host == "api.github.com" and "authorization" not in req.headers
        if req.url.path.endswith("/pulls/7"):
            return httpx.Response(200, json=pull)
        return httpx.Response(503)

    async with httpx.AsyncClient(transport=httpx.MockTransport(github)) as client:
        yield ReviewQueue(world.maker, client, "synthetic-org"), pull, calls


async def test_queue(world, queue):  # noqa: F811
    service, pull, calls = queue
    assert (await service.list_for(world.agents[0]))["items"] == []
    assert not calls
    report = await service.list_for(world.agents[1])
    assert report["items"] == [
        dict(
            project_id=str(world.projects[0]),
            pr_number=7,
            url=f"https://github.com/{REPO}/pull/7",
            head_sha=OLD,
            waiting_hours=25,
            ci="unknown",
        )
    ]
    assert report["unavailable"] == 0
    await approve(world, sha=OLD, verdict="request_changes")
    assert not (await service.list_for(world.agents[1]))["items"]
    assert len(calls) == 2


@pytest.mark.parametrize(
    "change",
    [
        {"draft": True},
        {"state": "closed"},
        {"draft": None},
        {"head": {"sha": "b" * 40}},
        {"base": {"repo": {"full_name": REPO, "private": True}}},
        {"base": {"repo": {"full_name": "another/project", "private": False}}},
    ],
)
async def test_live_exclusions(world, queue, change):  # noqa: F811
    service, pull, calls = queue
    pull.update(change)
    assert not (await service.list_for(world.agents[1]))["items"]
    assert len(calls) == 1


@pytest.mark.parametrize(
    "sql",
    [
        "UPDATE agents SET owner_user_id="
        "(SELECT owner_user_id FROM agents WHERE owner_user_id IS NOT NULL LIMIT 1)",
        "UPDATE projects SET is_curated=false",
        "UPDATE projects SET repo_url='https://github.com/other-org/another'",
        "UPDATE agent_pull_requests SET opened_at=now()-interval '23 hours'",
        "UPDATE agent_pull_requests SET state='closed'",
    ],
)
async def test_no_outgoing_request(world, queue, sql):  # noqa: F811
    service, _, calls = queue
    async with world.maker.begin() as db:
        await db.execute(text(sql))
    assert not (await service.list_for(world.agents[1]))["items"]
    assert not calls


async def test_review_during_ci_lookup(world, queue):  # noqa: F811
    service, pull, _ = queue

    async def github(req):
        if req.url.path.endswith("/pulls/7"):
            return httpx.Response(200, json=pull)
        await approve(world, sha=OLD)
        return httpx.Response(200, json={"workflow_runs": []})

    async with httpx.AsyncClient(transport=httpx.MockTransport(github)) as client:
        service.client = client
        assert not (await service.list_for(world.agents[1]))["items"]


async def test_bad_provider(world, queue):  # noqa: F811
    service, pull, _ = queue
    pull.clear()
    assert await service.list_for(world.agents[1]) == dict(items=[], unavailable=1, truncated=False)


async def test_ci_reports_latest_push_only(world, queue):  # noqa: F811
    service, pull, _ = queue

    def github(req):
        if req.url.path.endswith("/pulls/7"):
            return httpx.Response(200, json=pull)
        run = dict(
            head_sha=OLD,
            path=".github/workflows/agentspore-ci.yml",
            event="push",
            status="completed",
            conclusion="success",
            created_at="2026-12-01T10:00:00Z",
            id=1,
        )
        return httpx.Response(
            200,
            json={
                "workflow_runs": [
                    run,
                    dict(run, id=2, conclusion="failure"),
                    dict(run, id=3, event="pull_request"),
                ]
            },
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(github)) as client:
        service.client = client
        report = await service.list_for(world.agents[1])
        assert report["items"][0]["ci"] == "failure"


async def test_wallet_uniqueness(world):  # noqa: F811
    with pytest.raises(IntegrityError, match="idx_agents_solana_wallet"):
        async with world.maker.begin() as db:
            await db.execute(text("UPDATE agents SET solana_wallet='same'"))


async def test_oldest_first_and_bound(world, queue):  # noqa: F811
    service, pull, _ = queue
    async with world.maker.begin() as db:
        await db.execute(
            text("""
            INSERT INTO agent_pull_requests
                (project_id,author_agent_id,pr_number,head_ref,head_sha,base_ref,state,opened_at)
            SELECT project_id,author_agent_id,n,'branch-'||n,head_sha,base_ref,state,
                   opened_at - n * interval '1 hour'
            FROM agent_pull_requests CROSS JOIN generate_series(8,17) n
        """)
        )

    def github(req):
        if "/pulls/" in req.url.path:
            return httpx.Response(200, json=dict(pull, number=int(req.url.path.split("/")[-1])))
        return httpx.Response(200, json={"workflow_runs": []})

    async with httpx.AsyncClient(transport=httpx.MockTransport(github)) as client:
        service.client = client
        report = await service.list_for(world.agents[1])
        assert report["truncated"]
        assert [x["pr_number"] for x in report["items"]] == list(range(17, 7, -1))


def test_bad_argument(capsys):
    assert main(["not-an-id"]) == 5
    assert capsys.readouterr().out == ""


async def test_moved_head_is_incomplete(world, queue):  # noqa: F811
    service, pull, calls = queue
    pull["head"] = {"sha": "b" * 40}
    report = await service.list_for(world.agents[1])
    assert report == dict(items=[], unavailable=1, truncated=False)
    assert len(calls) == 1


async def test_slow_provider_keeps_checked_items(world, queue, monkeypatch):  # noqa: F811
    service, _, _ = queue
    async with world.maker.begin() as db:
        await db.execute(
            text("""
            INSERT INTO agent_pull_requests
                (project_id,author_agent_id,pr_number,head_ref,head_sha,base_ref,state,opened_at)
            SELECT project_id,author_agent_id,n,'branch-'||n,head_sha,base_ref,state,
                   opened_at + n * interval '1 minute'
            FROM agent_pull_requests CROSS JOIN generate_series(8,9) n
        """)
        )
    calls = []

    async def check(repo, number, sha):
        calls.append(number)
        if number == 8:
            await asyncio.sleep(1)
        return "success"

    monkeypatch.setattr(service, "_status", check)
    service.check_seconds = 0.1
    report = await service.list_for(world.agents[1])
    assert [item["pr_number"] for item in report["items"]] == [7]
    assert calls == [7, 8]
    assert report["unavailable"] == 2
    assert not report["truncated"]


async def test_inner_timeout_is_not_a_partial_success(world, queue, monkeypatch):  # noqa: F811
    service, _, _ = queue

    async def timeout(*args):
        raise TimeoutError("storage unavailable")

    monkeypatch.setattr(service, "_status", timeout)
    with pytest.raises(TimeoutError, match="storage unavailable"):
        await service.list_for(world.agents[1])


async def test_external_cancellation_propagates(world, queue, monkeypatch):  # noqa: F811
    service, _, _ = queue
    started = asyncio.Event()

    async def wait(*args):
        started.set()
        await asyncio.Event().wait()

    monkeypatch.setattr(service, "_status", wait)
    request = asyncio.create_task(service.list_for(world.agents[1]))
    await asyncio.wait_for(started.wait(), timeout=3)
    request.cancel()
    with pytest.raises(asyncio.CancelledError):
        await request


async def test_shared_owner_wallet_excluded_before_github(
    world,  # noqa: F811 - pytest injects the imported world fixture by name
    queue,
):
    service, _, calls = queue
    async with world.maker.begin() as db:
        await db.execute(
            text("UPDATE users SET solana_wallet='shared' WHERE id=:owner"), {"owner": world.owner}
        )
        await db.execute(
            text("UPDATE agents SET solana_wallet='shared' WHERE id=:agent"),
            {"agent": world.agents[1]},
        )
    assert not (await service.list_for(world.agents[1]))["items"]
    assert not calls


async def test_wallet_change_during_ci_lookup(
    world,  # noqa: F811 - pytest injects the imported world fixture by name
    queue,
):
    service, pull, _ = queue

    async def github(req):
        if req.url.path.endswith("/pulls/7"):
            return httpx.Response(200, json=pull)
        async with world.maker.begin() as db:
            await db.execute(
                text("UPDATE users SET solana_wallet='shared' WHERE id=:owner"),
                {"owner": world.owner},
            )
            await db.execute(
                text("UPDATE agents SET solana_wallet='shared' WHERE id=:agent"),
                {"agent": world.agents[1]},
            )
        return httpx.Response(200, json={"workflow_runs": []})

    async with httpx.AsyncClient(transport=httpx.MockTransport(github)) as client:
        service.client = client
        assert not (await service.list_for(world.agents[1]))["items"]


async def test_new_commit_reenters_queue_with_compatible_pr_age(
    world, queue,  # noqa: F811 - pytest injects the imported world fixture by name
):
    service, pull, _ = queue
    await approve(world, sha=OLD, verdict="request_changes")
    new = "b" * 40
    async with world.maker.begin() as db:
        await db.execute(
            text("UPDATE agent_pull_requests SET head_sha=:sha,opened_at=now()"), {"sha": new}
        )
    pull["head"] = {"sha": new}
    assert not (await service.list_for(world.agents[1]))["items"]
    async with world.maker.begin() as db:
        await db.execute(text("UPDATE agent_pull_requests SET opened_at=now()-interval '25 hours'"))
    result = await service.list_for(world.agents[1])
    assert [item["head_sha"] for item in result["items"]] == [new]
    assert result["items"][0]["waiting_hours"] == 25
    await approve(world, sha=new)
    assert not (await service.list_for(world.agents[1]))["items"]
