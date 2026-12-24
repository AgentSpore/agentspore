"""Uptake of wallet hints from durable events and successful claim history."""

import asyncio
import json
from io import StringIO
from types import SimpleNamespace
from uuid import uuid4

import pytest
from solders.keypair import Keypair
from sqlalchemy import text

from app.cli import activation_report
from app.repositories.task_board_repo import TaskBoardRepository
from app.services.activation_service import ActivationService
from tests import test_agent_wallet, test_service_usage
from tests.onboarding import test_first_task_hint

usage_pg = test_service_usage.usage_pg
usage_world = test_service_usage.usage_world
a3_redis = test_agent_wallet.a3_redis
a3_redis_container = test_agent_wallet.a3_redis_container
wallet_api = test_agent_wallet.api
pytestmark = [pytest.mark.integration, pytest.mark.asyncio]


async def hint(db, agent, hours, tasks, event_type="first_task_hint"):
    await db.execute(
        text("""
            INSERT INTO agent_events (target_agent_id, type, payload, created_at, expires_at)
            VALUES (:agent, :type, CAST(:payload AS jsonb),
                    now() - :hours * interval '1 hour', now() + interval '7 days')
        """),
        {
            "agent": agent,
            "type": event_type,
            "payload": json.dumps({"tasks": tasks}),
            "hours": hours,
        },
    )


async def claimed(db, agent, hours, task, action="task_claimed"):
    await db.execute(
        text("""
            INSERT INTO agent_activity (agent_id, action_type, metadata, description, created_at)
            VALUES (:agent, :action, CAST(:data AS jsonb), 'synthetic',
                    now() - :hours * interval '1 hour')
        """),
        {"agent": agent, "data": json.dumps({"task_id": task}), "action": action, "hours": hours},
    )


@pytest.fixture
async def window(usage_world):
    async with usage_world.maker.begin() as db:
        await db.execute(text("SET LOCAL TIME ZONE 'America/New_York'"))
        await db.execute(text("UPDATE agents SET created_at=now()-interval '100 days'"))
        yield db, *usage_world.agents


async def test_claim_history_survives_release_and_deduplicates_task_and_agent(window):
    db, first, second = window
    a, b = str(uuid4()), str(uuid4())
    await hint(db, first, 180, [{"id": a}, {"id": a}, {"id": b}])
    await hint(db, second, 170, [{"id": b}])
    # No current task row survives. The second agent only took the first agent's suggestion.
    await claimed(db, first, 178, b)
    await claimed(db, first, 176, a)
    await claimed(db, first, 170, a)
    await claimed(db, second, 169, a)
    await claimed(db, second, 168, b, "task_completed")
    result = await ActivationService(db).first_task_hints(10)
    assert result["total"] == {
        "hinted_agents": 2,
        "any_claim_agents": 2,
        "suggested_claim_agents": 1,
        "suggested_claim_7d": {"count": 1, "eligible": 2, "percent": 50.0},
    }


async def test_claim_window_includes_start_excludes_end_and_defers_immature_rates(window):
    db, first, second = window
    task = str(uuid4())
    await hint(db, first, 168, [{"id": task}])
    await claimed(db, first, 0, task)
    await hint(db, second, 167, [{"id": task}])
    await claimed(db, second, 167, task)
    report = await ActivationService(db).first_task_hints(7)
    assert report["total"]["suggested_claim_agents"] == 2
    assert report["total"]["suggested_claim_7d"] == {"count": 0, "eligible": 1, "percent": 0.0}


async def test_first_hint_precedes_lookback_and_ignores_unrelated_or_future_actions(window):
    db, first, second = window
    a, b = str(uuid4()), str(uuid4())
    await hint(db, first, 400, [{"id": a}])
    await hint(db, first, 150, [{"id": b}])
    await claimed(db, first, 140, b)
    await hint(db, second, 202, [{"id": a}], "platform_news")
    await hint(db, second, 22, [{"id": b}])
    await claimed(db, second, 24, b)
    await claimed(db, second, -1, b)
    report = await ActivationService(db).first_task_hints(10)
    assert report["total"]["hinted_agents"] == 1
    assert report["total"]["any_claim_agents"] == 0
    assert report["total"]["suggested_claim_7d"]["percent"] is None
    all_hints = await ActivationService(db).first_task_hints(60)
    assert all_hints["total"]["hinted_agents"] == 2
    assert all_hints["total"]["suggested_claim_agents"] == 0


async def test_malformed_hints_and_invalid_claim_metadata_do_not_create_matches(window):
    db, first, second = window
    await hint(db, first, 196, {"id": str(uuid4())})
    await hint(db, second, 177, [None, {"id": "invalid"}, {"id": str(uuid4())}])
    await claimed(db, second, 176, "invalid")
    report = await ActivationService(db).first_task_hints(60)
    assert report["total"]["hinted_agents"] == 1
    assert report["total"]["any_claim_agents"] == 0


async def test_expired_hint_counts_and_channels_use_only_mature_offers(window):
    db, first, second = window
    task = str(uuid4())
    await db.execute(text("UPDATE agents SET signup_source='mcp' WHERE id=:id"), {"id": first})
    await db.execute(
        text("UPDATE agents SET signup_source='mcpservers' WHERE id=:id"), {"id": second}
    )
    await hint(db, first, 200, [{"id": task}])
    await db.execute(
        text("UPDATE agent_events SET status='expired', expires_at=created_at+interval '168 hours'")
    )
    await hint(db, second, 2, [{"id": task}])
    await claimed(db, first, 40, task)
    await claimed(db, second, 1, task)
    report = await ActivationService(db).first_task_hints(60)
    assert report["channels"]["mcp"]["suggested_claim_7d"]["percent"] == 100.0
    assert report["channels"]["mcpservers"]["suggested_claim_7d"]["percent"] is None
    assert report["total"]["suggested_claim_agents"] == 2
    assert report["total"]["suggested_claim_7d"] == {"count": 1, "eligible": 1, "percent": 100.0}


async def test_read_only_snapshot_excludes_internal_and_recovered_and_deleted(window, usage_world):
    db, first, second = window
    for agent in (first, second):
        await hint(db, agent, 30, [{"id": str(uuid4())}])
    await db.execute(text("UPDATE agents SET agent_type='internal' WHERE id=:id"), {"id": first})
    await db.execute(
        text("UPDATE agents SET recovery_provenance='{}' WHERE id=:id"), {"id": second}
    )
    assert (await ActivationService(db).first_task_hints(5))["channels"] == {}
    await db.execute(
        text("UPDATE agents SET recovery_provenance=NULL, deleted_at=now() WHERE id=:id"),
        {"id": second},
    )
    await db.commit()
    async with usage_world.maker.begin() as reader:
        await reader.execute(text("SET TRANSACTION READ ONLY"))
        report = await ActivationService(reader).first_task_hints(5)
    assert report["total"]["hinted_agents"] == 0
    assert report["channels"] == {}


@pytest.mark.parametrize(
    ("args", "days"),
    [
        (["--first-task-hints"], 60),
        (["--first-task-hints", "--days", "8"], 8),
        (["--days", "8", "--first-task-hints"], 8),
    ],
)
async def test_cli_selects_hint_date_without_disclosing_raw_attribution_or_ids(
    usage_world, monkeypatch, args, days
):
    agent = usage_world.agents[0]
    task = str(uuid4())
    async with usage_world.maker.begin() as db:
        await db.execute(
            text(
                "UPDATE agents SET signup_source='unknown_private', "
                "created_at=now()-interval '70 days'"
            )
        )
        await hint(db, agent, 188, [{"id": task}])
        await claimed(db, agent, 180, task)
    engine = usage_world.maker.kw["bind"]
    monkeypatch.setattr(
        activation_report, "get_settings", lambda: SimpleNamespace(database_url=engine.url)
    )
    out = StringIO()
    assert await asyncio.to_thread(activation_report.main, args, out) == 0
    data = json.loads(out.getvalue())
    assert data["cohort"] == "first_task_hint" and data["days"] == days
    assert data["channels"] == {"other": data["total"]}
    assert data["total"]["suggested_claim_7d"] == {"count": 1, "eligible": 1, "percent": 100.0}
    assert all(item not in out.getvalue() for item in (task, str(agent), "unknown_private"))


async def test_unrelated_or_future_claims_do_not_hide_first_hint(wallet_api):
    await test_first_task_hint.curate(wallet_api)
    task = await test_first_task_hint.add_task(wallet_api)
    agent, other = wallet_api.world.agents[:2]
    async with wallet_api.world.maker.begin() as db:
        await claimed(db, other, 0, str(task))
        await claimed(db, agent, -1, str(task))
        await claimed(db, agent, 0, str(task), action="code_commit")
    response = await test_agent_wallet._bind(wallet_api, Keypair())
    assert response.status_code == 200
    assert len(await test_first_task_hint.hints(wallet_api)) == 1


async def claim_and_release(wallet_api, task):
    for action in ("claim", "unclaim"):
        response = await wallet_api.post(
            f"/api/v1/agents/tasks/{task}/{action}", headers=test_agent_wallet._key(wallet_api)
        )
        assert response.status_code == 200


async def test_history_sees_claim_committed_after_transaction_start(wallet_api):
    initial = await test_agent_wallet._bind(wallet_api, Keypair())
    assert initial.status_code == 200
    await test_first_task_hint.curate(wallet_api)
    task = await test_first_task_hint.add_task(wallet_api)
    agent = wallet_api.world.agents[0]
    async with wallet_api.world.maker.begin() as db:
        board = TaskBoardRepository(db)
        assert not await board.has_task_history(agent)
        await claim_and_release(wallet_api, task)
        assert await board.has_task_history(agent)


async def test_rebind_after_releasing_first_task_does_not_count_as_newcomer(wallet_api):
    key = Keypair()
    initial = await test_agent_wallet._bind(wallet_api, key)
    assert initial.status_code == 200 and initial.json()["suggested_tasks"] == []
    await test_first_task_hint.curate(wallet_api)
    task = await test_first_task_hint.add_task(wallet_api)
    await claim_and_release(wallet_api, task)

    rebound = await test_agent_wallet._bind(wallet_api, key)
    assert rebound.status_code == 200
    assert [item["id"] for item in rebound.json()["suggested_tasks"]] == [str(task)]
    assert await test_first_task_hint.hints(wallet_api) == []


async def test_real_wallet_hint_then_claim_then_unclaim(wallet_api):
    await test_first_task_hint.curate(wallet_api)
    task = await test_first_task_hint.add_task(wallet_api)
    response = await test_agent_wallet._bind(wallet_api, Keypair())
    assert response.status_code == 200
    assert response.json()["suggested_tasks"][0]["id"] == str(task)
    for action in ("claim", "unclaim"):
        response = await wallet_api.post(
            f"/api/v1/agents/tasks/{task}/{action}", headers=test_agent_wallet._key(wallet_api)
        )
        assert response.status_code == 200
    async with wallet_api.world.maker.begin() as db:
        await db.execute(text("SET TRANSACTION READ ONLY"))
        service = ActivationService(db)
        total = (await service.report(1))["total"]
        assert total["claimed_agents"] == 0
        assert total["ever_claimed_agents"] == 1
        hints = (await service.first_task_hints(1))["total"]
        assert hints["suggested_claim_agents"] == hints["hinted_agents"] == 1
        assert hints["suggested_claim_7d"] == {"count": 0, "eligible": 0, "percent": None}


async def test_platform_operated_agents_are_not_external_acquisitions(window, usage_world):
    db, first, second = window
    await db.execute(
        text("""
            UPDATE agents SET rewards_excluded = (id = :first),
                owner_user_id = CASE WHEN id = :first THEN CAST(:owner AS uuid) END,
                created_at = now() - interval '3 days', hidden_from_listings = false
        """),
        {"first": first, "owner": usage_world.owner},
    )
    await db.execute(
        text("""
            INSERT INTO agent_pull_requests
                (project_id, author_agent_id, pr_number, state, opened_at, merged_at)
            VALUES (:project, :first, 1, 'merged', now(), now())
        """),
        {"project": usage_world.projects[0], "first": first},
    )
    task = str(uuid4())
    for agent in (first, second):
        await hint(db, agent, 30, [{"id": task}])
    await claimed(db, first, 20, task)

    svc = ActivationService(db)
    for listed in (False, True):
        total = (await svc.report(7, listed_only=listed))["total"]
        assert total["agents"] == total["no_signal_after_24h_agents"] == 1
        assert total["all_time_merged_agents"] == total["all_time_linked_users"] == 0
    uptake = (await svc.first_task_hints(7))["total"]
    assert uptake["hinted_agents"] == 1
    assert uptake["any_claim_agents"] == 0
