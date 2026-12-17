"""Webhook delivery lifetime and concurrent configuration changes."""

import asyncio

import pytest
from sqlalchemy import text
from test_service_usage import usage_pg as usage_pg
from test_service_usage import usage_world as usage_world

from app.repositories.agent_webhook_repo import AgentWebhookRepository
from app.services import agent_webhook_service as hooks

pytestmark = pytest.mark.integration
URL = "https://receiver.example/hook"


@pytest.fixture
async def sender(usage_world, monkeypatch):  # noqa: F811 - imported fixture
    agent = str(usage_world.agents[0])
    maker = usage_world.maker
    monkeypatch.setattr(hooks, "async_session_maker", maker)
    monkeypatch.setattr(hooks.AgentWebhookService, "BACKOFF_SECONDS", (0, 0, 0))
    async with maker.begin() as db:
        await AgentWebhookRepository(db).update_webhook(agent, URL, "first")
    return agent, maker


async def state(agent, maker):
    async with maker() as db:
        return (
            await db.execute(
                text("""
            SELECT webhook_failures_count, webhook_disabled,
                   (SELECT count(*) FROM webhook_dead_letter WHERE agent_id = :agent)
            FROM agents WHERE id = :agent
        """),
                {"agent": agent},
            )
        ).one()


@pytest.mark.parametrize("url,secret", [(None, None), (URL, "next"), (URL + "/new", "first")])
async def test_stop_retry_when_configuration_changes(sender, monkeypatch, url, secret):
    agent, maker = sender
    calls = []

    async def send(target, payload, headers):
        calls.append(target)
        async with maker.begin() as db:
            await AgentWebhookRepository(db).update_webhook(agent, url, secret)
        return 503

    monkeypatch.setattr(hooks, "post_webhook", send)
    assert not await hooks.AgentWebhookService.deliver(agent, {"type": "pr_review"})
    assert calls == [URL]
    assert await state(agent, maker) == (0, False, 0)


async def test_parallel_failures_disable_at_threshold(sender, monkeypatch):
    agent, maker = sender
    barrier = asyncio.Barrier(2)
    async with maker.begin() as db:
        await db.execute(
            text("UPDATE agents SET webhook_failures_count=8 WHERE id=:id"), {"id": agent}
        )

    async def send(*args):
        await asyncio.wait_for(barrier.wait(), 3)
        return 503

    monkeypatch.setattr(hooks, "post_webhook", send)
    assert await asyncio.gather(
        *(hooks.AgentWebhookService.deliver(agent, {"type": "pr_review"}) for _ in range(2))
    ) == [False, False]
    assert await state(agent, maker) == (10, True, 2)


async def test_http_does_not_hold_database_connection(sender, monkeypatch):
    agent, maker = sender
    connections = []

    async def send(*args):
        connections.append(maker.kw["bind"].pool.checkedout())
        return 204

    monkeypatch.setattr(hooks, "post_webhook", send)
    assert await hooks.AgentWebhookService.deliver(agent, {"type": "pr_review"})
    assert connections == [0]


async def test_accepted_event_is_not_reposted_on_counter_error(sender, monkeypatch):
    agent, _ = sender
    calls = []

    async def send(*args):
        calls.append(True)
        return 204

    async def fail(*args):
        raise RuntimeError("counter unavailable")

    monkeypatch.setattr(hooks, "post_webhook", send)
    monkeypatch.setattr(AgentWebhookRepository, "reset_failures", fail)
    assert await hooks.AgentWebhookService.deliver(agent, {"type": "pr_review"})
    assert calls == [True]


@pytest.mark.parametrize("final_status", [204, 503])
async def test_last_response_cannot_change_replacement_counters(sender, monkeypatch, final_status):
    agent, maker = sender
    calls = []

    async def send(target, payload, headers):
        calls.append(target)
        if len(calls) < 3:
            return 503
        async with maker.begin() as db:
            repo = AgentWebhookRepository(db)
            await repo.update_webhook(agent, URL, "replacement")
            await repo.record_failure(agent, 1, False)
        return final_status

    monkeypatch.setattr(hooks, "post_webhook", send)
    delivered = await hooks.AgentWebhookService.deliver(agent, {"type": "pr_review"})
    assert delivered == (final_status == 204)
    assert calls == [URL] * 3
    assert await state(agent, maker) == (1, False, 0)
