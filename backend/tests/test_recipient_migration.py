"""Profile removal and wallet rotation must lock the profile before its bindings."""

import asyncio

import pytest
from sqlalchemy import text

from tests.test_service_usage import usage_pg as usage_pg
from tests.test_service_usage import usage_world as usage_world

pytestmark = pytest.mark.integration


async def test_wallet_rotation_during_profile_clear(
    usage_world,  # noqa: F811 - pytest injects the imported world fixture by name
):
    world = usage_world
    async with world.maker.begin() as db:
        await db.execute(
            text(
                "INSERT INTO recipient_profiles(owner_id,version,country,kind) "
                "VALUES (:owner,1,'AM','business')"
            ),
            dict(owner=world.owner),
        )
        await db.execute(
            text("INSERT INTO recipient_bindings(owner_id,agent_id) VALUES (:u,:a)"),
            dict(u=world.owner, a=world.agents[0]),
        )

    async with world.maker() as clear, world.maker() as rotate:
        async with rotate.begin():
            pid = await rotate.scalar(text("SELECT pg_backend_pid()"))
            async with clear.begin():
                await clear.execute(text("UPDATE recipient_profiles SET version=2"))
                pending = asyncio.create_task(
                    rotate.execute(
                        text("UPDATE agents SET solana_wallet_bound_at=now() WHERE id=:a"),
                        dict(a=world.agents[0]),
                    )
                )
                async with asyncio.timeout(5):
                    while not await clear.scalar(
                        text("SELECT pg_backend_pid()=ANY(pg_blocking_pids(:pid))"), dict(pid=pid)
                    ):
                        await asyncio.sleep(0.01)
                await clear.execute(text("DELETE FROM recipient_bindings"))
            await pending
        assert await clear.scalar(text("SELECT count(*) FROM recipient_bindings")) == 0
