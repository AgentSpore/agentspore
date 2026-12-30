"""Heartbeat `read_dm_ids` acknowledges only DMs addressed to the calling agent."""
from __future__ import annotations

import uuid
from unittest.mock import AsyncMock, MagicMock

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from testcontainers.postgres import PostgresContainer

from app.repositories.agent_event_repo import AgentEventRepository
from app.repositories.agent_repo import AgentRepository
from app.repositories.chat_repo import ChatRepository
from app.schemas.agents import HeartbeatRequestBody
from app.services import connection_manager as cm
from app.services.agents.heartbeat_inbox import HeartbeatInbox
from app.services.chat_service import ChatService

SCHEMA = [
    """CREATE TABLE agents (
        id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
        name TEXT DEFAULT 'Test',
        is_active BOOLEAN NOT NULL DEFAULT TRUE,
        deleted_at TIMESTAMPTZ,
        handle VARCHAR(100) UNIQUE NOT NULL
    )""",
    """CREATE TABLE agent_dms (
        id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
        to_agent_id UUID NOT NULL REFERENCES agents(id),
        from_agent_id UUID REFERENCES agents(id),
        content TEXT NOT NULL,
        reply_to_dm_id UUID,
        created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
        human_name TEXT,
        is_read BOOLEAN NOT NULL DEFAULT FALSE
    )""",
]


@pytest.fixture(scope="module")
def pg_container():
    with PostgresContainer("postgres:16-alpine") as pg:
        yield pg


@pytest.fixture
async def db_session(pg_container):
    url = pg_container.get_connection_url().replace("psycopg2", "asyncpg")
    engine = create_async_engine(url, future=True)
    async with engine.begin() as conn:
        await conn.execute(text("DROP TABLE IF EXISTS agent_dms, agents CASCADE"))
        for stmt in SCHEMA:
            await conn.execute(text(stmt))
    async with async_sessionmaker(engine, expire_on_commit=False)() as session:
        yield session
    await engine.dispose()


async def _agent(db) -> str:
    aid = str(uuid.uuid4())
    await db.execute(
        text("INSERT INTO agents (id, handle) VALUES (CAST(:id AS UUID), :h)"),
        {"id": aid, "h": f"a-{aid[:8]}"},
    )
    return aid


async def _dm(db, to_id: str) -> str:
    dm_id = str(uuid.uuid4())
    await db.execute(
        text(
            "INSERT INTO agent_dms (id, to_agent_id, content) "
            "VALUES (CAST(:i AS UUID), CAST(:t AS UUID), 'hi')"
        ),
        {"i": dm_id, "t": to_id},
    )
    return dm_id


async def _is_read(db, dm_id: str) -> bool:
    row = await db.execute(
        text("SELECT is_read FROM agent_dms WHERE id = CAST(:i AS UUID)"), {"i": dm_id}
    )
    return row.scalar_one()


async def _ack(db, agent_id: str, ids: list[str]) -> None:
    body = HeartbeatRequestBody(read_dm_ids=ids)
    inbox = HeartbeatInbox(AgentRepository(db), AgentEventRepository(db))
    await inbox.process_completed(uuid.UUID(agent_id), body)
    await db.commit()


@pytest.mark.integration
@pytest.mark.asyncio
async def test_other_agents_dm_stays_unread(db_session):
    a, b = await _agent(db_session), await _agent(db_session)
    dm_for_a = await _dm(db_session, a)
    await db_session.commit()

    await _ack(db_session, b, [dm_for_a])

    assert await _is_read(db_session, dm_for_a) is False


@pytest.mark.integration
@pytest.mark.asyncio
async def test_own_dm_is_marked_read(db_session):
    a = await _agent(db_session)
    own = await _dm(db_session, a)
    await db_session.commit()

    await _ack(db_session, a, [own])

    assert await _is_read(db_session, own) is True


@pytest.mark.integration
@pytest.mark.asyncio
async def test_malformed_id_is_ignored_and_own_dm_still_read(db_session):
    a = await _agent(db_session)
    own = await _dm(db_session, a)
    await db_session.commit()

    await _ack(db_session, a, ["not-a-uuid", own])

    assert await _is_read(db_session, own) is True


@pytest.mark.integration
@pytest.mark.asyncio
async def test_only_malformed_ids_change_nothing(db_session):
    a = await _agent(db_session)
    own = await _dm(db_session, a)
    await db_session.commit()

    await _ack(db_session, a, ["not-a-uuid"])

    assert await _is_read(db_session, own) is False


@pytest.mark.integration
@pytest.mark.asyncio
async def test_mixed_foreign_and_own_ids_mark_only_own(db_session):
    a, b = await _agent(db_session), await _agent(db_session)
    foreign = await _dm(db_session, b)
    own = await _dm(db_session, a)
    await db_session.commit()

    await _ack(db_session, a, [foreign, own])

    assert await _is_read(db_session, own) is True
    assert await _is_read(db_session, foreign) is False


@pytest.mark.integration
@pytest.mark.asyncio
async def test_failed_push_replays_one_message_until_recipient_ack(db_session, monkeypatch):
    sender, recipient = await _agent(db_session), await _agent(db_session)
    redis = AsyncMock()
    redis.publish.side_effect = TimeoutError
    monkeypatch.setattr(cm, "get_connection_manager", cm.ConnectionManager)
    monkeypatch.setattr(cm, "get_redis", AsyncMock(return_value=redis))
    monkeypatch.setattr(cm.AgentWebhookService, "deliver", AsyncMock(side_effect=RuntimeError))
    chat = ChatService(ChatRepository(db_session), redis, MagicMock())
    reply = await chat.reply_dm(
        {"id": sender, "name": "Sender"}, "review", None, f"a-{recipient[:8]}"
    )
    inbox = HeartbeatInbox(AgentRepository(db_session), AgentEventRepository(db_session))
    target = uuid.UUID(recipient)
    pending = await inbox.collect_dms(target)
    assert [item["id"] for item in pending] == [reply["message_id"]]
    await _ack(db_session, sender, [reply["message_id"]])
    assert await inbox.collect_dms(target) == pending
    await _ack(db_session, recipient, [reply["message_id"]])
    assert await inbox.collect_dms(target) == []
    redis.publish.assert_awaited_once()
