"""After-commit hooks never undo or fail a transaction that already committed."""

from collections.abc import AsyncGenerator
from typing import cast
from unittest.mock import AsyncMock

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.core import database
from app.core.database import AFTER_COMMIT_KEY, get_db, run_after_commit


class FakeSession:
    def __init__(self) -> None:
        self.info: dict = {}
        self.commit = AsyncMock()
        self.rollback = AsyncMock()
        self.close = AsyncMock()

    async def __aenter__(self) -> "FakeSession":
        return self

    async def __aexit__(self, *_: object) -> bool:
        return False


async def broken_hook() -> None:
    raise TypeError("hook bug")


@pytest.fixture
def session(monkeypatch):
    fake = FakeSession()
    monkeypatch.setattr(database, "async_session_maker", lambda: fake)
    return fake


@pytest.mark.asyncio
async def test_failing_hook_does_not_stop_later_hooks():
    ran = []

    async def good_hook() -> None:
        ran.append("good")

    fake = FakeSession()
    fake.info[AFTER_COMMIT_KEY] = {broken_hook, good_hook}
    await run_after_commit(cast(AsyncSession, fake))
    assert ran == ["good"]
    assert AFTER_COMMIT_KEY not in fake.info


@pytest.mark.asyncio
async def test_get_db_survives_a_failing_hook_after_commit(session):
    ran = []

    async def good_hook() -> None:
        ran.append("good")

    generator = cast(AsyncGenerator, get_db())
    assert await generator.__anext__() is session
    session.info[AFTER_COMMIT_KEY] = {broken_hook, good_hook}
    with pytest.raises(StopAsyncIteration):
        await generator.__anext__()
    session.commit.assert_awaited_once()
    session.rollback.assert_not_awaited()
    assert ran == ["good"]


@pytest.mark.asyncio
async def test_get_db_runs_no_hooks_when_the_commit_fails(session):
    ran = []

    async def hook() -> None:
        ran.append("ran")

    session.commit.side_effect = RuntimeError("commit failed")
    generator = cast(AsyncGenerator, get_db())
    await generator.__anext__()
    session.info[AFTER_COMMIT_KEY] = {hook}
    with pytest.raises(RuntimeError, match="commit failed"):
        await generator.__anext__()
    assert ran == []
    session.rollback.assert_awaited_once()
