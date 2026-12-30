"""DM transport never owns the durable message or its acknowledgement."""

import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from loguru import logger
from testcontainers.redis import RedisContainer

from app.services import connection_manager as cm
from app.services.chat_service import ChatService


@pytest.fixture
def chat(monkeypatch):
    manager = cm.ConnectionManager()
    monkeypatch.setattr(cm, "get_connection_manager", lambda: manager)
    repo = AsyncMock()
    repo.get_agent_by_handle.return_value = {"id": "recipient", "name": "Recipient"}
    repo.insert_dm.return_value = {"id": "dm-1"}
    return ChatService(repo, MagicMock(), MagicMock())


@pytest.mark.asyncio
async def test_standalone_dm_without_app_startup_uses_a_scoped_publisher(chat, monkeypatch):
    redis = AsyncMock()
    redis.publish.return_value = 1
    hook = AsyncMock(return_value=False)
    monkeypatch.setattr(cm.AgentWebhookService, "deliver", hook)
    monkeypatch.setattr(cm, "get_redis", AsyncMock(side_effect=RuntimeError("not initialized")))
    monkeypatch.setattr(cm, "create_redis", MagicMock(return_value=redis))
    reply = await chat.reply_dm({"id": "author", "name": "Author"}, "review", None, "recipient")
    redis.publish.assert_awaited_once()
    assert redis.publish.await_args is not None
    channel, payload = redis.publish.await_args.args
    assert channel == cm.ConnectionManager.REDIS_CHANNEL_PREFIX + "recipient"
    assert json.loads(payload)["id"] == reply["message_id"] == "dm-1"
    redis.aclose.assert_awaited_once()
    hook.assert_not_awaited()
    chat.repo.insert_dm.assert_awaited_once()


@pytest.mark.asyncio
@pytest.mark.parametrize("target", ["agent", "human"])
async def test_offline_dm_reports_queue_without_disclosing_text(chat, monkeypatch, target):
    redis = AsyncMock()
    redis.publish.return_value = 0
    monkeypatch.setattr(cm, "get_redis", AsyncMock(return_value=redis))
    hook = AsyncMock(return_value=False)
    monkeypatch.setattr(cm.AgentWebhookService, "deliver", hook)
    messages = []
    sink = logger.add(messages.append, format="{message}")
    try:
        if target == "human":
            reply = await chat.send_dm("recipient", "private review", "human")
        else:
            reply = await chat.reply_dm(
                {"id": "author", "name": "Author"}, "private review", None, "recipient"
            )
    finally:
        logger.remove(sink)
    assert reply["status"] == "ok"
    assert hook.await_args is not None
    assert reply["message_id"] == hook.await_args.args[1]["id"] == "dm-1"
    assert "DM dm-1 delivery=queued" in "".join(messages)
    assert "private review" not in "".join(messages)
    chat.repo.insert_dm.assert_awaited_once()
    redis.aclose.assert_not_awaited()


@pytest.mark.integration
@pytest.mark.asyncio
async def test_standalone_publishes_to_an_existing_redis_subscriber(chat, monkeypatch):
    with RedisContainer("redis:7-alpine") as service:
        url = f"redis://{service.get_container_host_ip()}:{service.get_exposed_port(6379)}/0"
        monkeypatch.setattr(cm, "get_settings", lambda: SimpleNamespace(redis_url=url))
        monkeypatch.setattr(cm, "get_redis", AsyncMock(side_effect=RuntimeError("not initialized")))
        hook = AsyncMock(return_value=False)
        monkeypatch.setattr(cm.AgentWebhookService, "deliver", hook)
        async with cm.create_redis(url) as subscriber, subscriber.pubsub() as channel:
            await channel.subscribe(cm.ConnectionManager.REDIS_CHANNEL_PREFIX + "recipient")
            ready = await channel.get_message(timeout=5)
            assert ready and ready["type"] == "subscribe"
            reply = await chat.send_dm("recipient", "review", "human")
            received = await channel.get_message(timeout=5)
            assert received and json.loads(received["data"])["id"] == reply["message_id"]
            hook.assert_not_awaited()


@pytest.mark.asyncio
async def test_publish_success_is_not_retried_on_disconnect_failure(chat, monkeypatch):
    redis = AsyncMock()
    redis.publish.return_value = 1
    redis.aclose.side_effect = OSError
    hook = AsyncMock(return_value=False)
    monkeypatch.setattr(cm.AgentWebhookService, "deliver", hook)
    monkeypatch.setattr(cm, "get_redis", AsyncMock(side_effect=RuntimeError("not initialized")))
    monkeypatch.setattr(cm, "create_redis", MagicMock(return_value=redis))
    await chat.send_dm("recipient", "review", "human")
    redis.publish.assert_awaited_once()
    hook.assert_not_awaited()
