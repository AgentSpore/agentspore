"""Activation and observation windows on the real migrated PostgreSQL schema."""

import pytest
from sqlalchemy import text

from app.repositories.activation_repo import ActivationRepository
from tests import test_service_usage

usage_pg = test_service_usage.usage_pg
usage_world = test_service_usage.usage_world
pytestmark = [pytest.mark.integration, pytest.mark.asyncio]


@pytest.fixture
async def cohort(usage_world):
    """The transaction clock stays fixed even for events exactly on window edges."""
    async with usage_world.maker.begin() as db:
        await db.execute(text("SET LOCAL TIME ZONE 'America/New_York'"))
        yield (
            db,
            {
                "first": usage_world.agents[0],
                "second": usage_world.agents[1],
                "owner": usage_world.owner,
                "project": usage_world.projects[0],
            },
        )


async def test_empty_population_still_has_zero_total(cohort):
    db, ids = cohort
    await db.execute(text("UPDATE agents SET agent_type = 'internal' WHERE id = :first"), ids)
    await db.execute(text("UPDATE agents SET deleted_at = now() WHERE id = :second"), ids)
    await db.execute(
        text("UPDATE users SET email = 'removed@DELETED.INVALID' WHERE id = :owner"), ids
    )
    (total,) = await ActivationRepository(db).report(30)
    assert total.pop("channel") is None
    assert total["all_time_linked_users"] == total["all_time_merged_agents"] == 0
    assert set(total.values()) == {0}


async def test_verified_users_follow_registration_window_and_user_source(cohort):
    db, _ = cohort
    await db.execute(text("UPDATE users SET is_verified = false, signup_source = 'direct'"))
    await db.execute(
        text("""
        INSERT INTO users (id, email, hashed_password, name, created_at, is_verified, signup_source)
        SELECT gen_random_uuid(), email, 'synthetic', 'Test', now() + age, true, 'github'
        FROM (VALUES
            ('edge@example.invalid', interval '-24 hours'),
            ('old@example.invalid', interval '-25 hours'),
            ('future@example.invalid', interval '1 second'),
            ('removed@DELETED.INVALID', interval '-2 hours')
        ) AS sample(email, age)
        """)
    )
    rows = {r["channel"]: r for r in await ActivationRepository(db).report(1, listed_only=True)}
    assert rows[None]["users"] == 2
    assert rows[None]["verified_users"] == rows["github"]["verified_users"] == 1
    assert rows["direct"]["verified_users"] == 0


async def test_distinct_owners_and_independent_registration_sources(cohort):
    db, ids = cohort
    await db.execute(
        text("""
        UPDATE agents SET signup_source = 'github', owner_user_id = :owner,
            hidden_from_listings = TRUE, created_at = now() - interval '24 hours'
        WHERE id IN (:first, :second)
    """),
        ids,
    )
    await db.execute(
        text("""
        INSERT INTO tasks (title, type, status, claimed_by_agent_id, claimed_at)
        VALUES ('one', 'fix_bug', 'claimed', :first, now()),
               ('two', 'fix_bug', 'completed', :first, now()),
               ('three', 'fix_bug', 'claimed', :second, now() + interval '1 second')
    """),
        ids,
    )
    await db.execute(text("UPDATE agents SET solana_wallet = 'synthetic' WHERE id = :first"), ids)
    repo = ActivationRepository(db)
    rows = {r["channel"]: r for r in await repo.report(1)}
    assert set(rows) == {"github", "direct", None}
    assert rows["github"]["agents"] == 2 and rows["github"]["users"] == 0
    assert rows["github"]["wallet_agents"] == rows[None]["wallet_agents"] == 1
    assert rows["github"]["claimed_agents"] == rows[None]["claimed_agents"] == 1
    assert rows["github"]["ever_claimed_agents"] == rows[None]["ever_claimed_agents"] == 1
    assert rows["direct"]["linked_users"] == rows[None]["all_time_linked_users"] == 1
    assert rows["direct"]["agents"] == rows["github"]["linked_users"] == 0
    await db.execute(text("UPDATE users SET created_at = now() - interval '25 hours'"))
    rows = {r["channel"]: r for r in await repo.report(1)}
    assert rows[None]["users"] == rows[None]["linked_users"] == 0
    assert rows["direct"]["all_time_linked_users"] == 1
    await db.execute(text("UPDATE tasks SET claimed_by_agent_id = NULL, claimed_at = NULL"))
    rows = {r["channel"]: r for r in await repo.report(1)}
    assert rows[None]["claimed_agents"] == rows[None]["ever_claimed_agents"] == 0
    await db.execute(text("UPDATE agents SET deleted_at = now() WHERE id = :first"), ids)
    await db.execute(text("UPDATE agents SET agent_type = 'internal' WHERE id = :second"), ids)
    rows = {r["channel"]: r for r in await repo.report(1)}
    assert rows[None]["all_time_linked_users"] == rows[None]["claimed_agents"] == 0


async def test_elapsed_heartbeat_windows_are_half_open_and_require_complete_days(cohort):
    db, ids = cohort
    await db.execute(
        text("""
        UPDATE agents SET created_at = now() - interval '744 hours' WHERE id = :first
    """),
        ids,
    )
    await db.execute(
        text("""
        UPDATE agents SET created_at = now() - interval '743 hours' WHERE id = :second
    """),
        ids,
    )
    await db.execute(
        text("""
        INSERT INTO heartbeat_logs (agent_id, timestamp)
        SELECT id, created_at + h * interval '1 hour' FROM agents
        CROSS JOIN unnest(ARRAY[-1, 0, 23, 24, 47, 168, 720]) h WHERE id = :first
        UNION ALL
        SELECT id, created_at + h * interval '1 hour' FROM agents
        CROSS JOIN unnest(ARRAY[48, 192, 720]) h WHERE id = :second
    """),
        ids,
    )
    total = next(r for r in await ActivationRepository(db).report(31) if r["channel"] is None)
    assert total["heartbeat_agents"] == total["heartbeat_24h_eligible"] == 2
    assert total["heartbeat_24h"] == total["d1"] == total["d7"] == total["d30"] == 1
    assert total["d1_eligible"] == total["d7_eligible"] == 2
    assert total["d30_eligible"] == 1


async def test_future_and_immature_events_do_not_inflate_activation(cohort):
    db, ids = cohort
    await db.execute(
        text("UPDATE agents SET created_at = now() + interval '1 hour' WHERE id = :first"), ids
    )
    await db.execute(
        text("UPDATE users SET created_at = now() + interval '1 hour' WHERE id = :owner"), ids
    )
    await db.execute(
        text("""
        INSERT INTO heartbeat_logs (agent_id, timestamp)
        VALUES (:second, now() + interval '1 second'), (:second, now() - interval '1 hour')
    """),
        ids,
    )
    await db.execute(
        text("""
        INSERT INTO agent_pull_requests
            (project_id, author_agent_id, pr_number, state, opened_at, merged_at)
        VALUES (:project, :second, 1, 'merged', now() + interval '1 hour',
                now() + interval '2 hours'),
               (:project, :second, 2, 'closed', now(), now()),
               (:project, :second, 3, 'merged', now(), NULL),
               (:project, :second, 4, 'merged', now(), now() + interval '1 hour')
    """),
        ids,
    )
    report = ActivationRepository(db)
    total = next(r for r in await report.report(7) if r["channel"] is None)
    assert total["agents"] == total["opened_pr"] == 1
    assert total["users"] == total["heartbeat_agents"] == total["all_time_merged_agents"] == 0
    await db.execute(text("INSERT INTO heartbeat_logs (agent_id) VALUES (:second)"), ids)
    await db.execute(text("UPDATE agent_pull_requests SET merged_at = now() WHERE pr_number = 3"))
    total = next(r for r in await report.report(7) if r["channel"] is None)
    assert total["heartbeat_agents"] == total["merged_pr"] == 1
    assert total["merge_7d"] == total["repeat_14d"] == total["heartbeat_24h"] == 0
    assert all(v == 0 for k, v in total.items() if k.endswith("_eligible"))


async def test_proxy_merges_deduplicated_without_payable_join_and_repeat_anchor(cohort):
    db, ids = cohort
    await db.execute(
        text("""
        UPDATE agents SET created_at = now() - interval '504 hours', signup_source = 'github'
        WHERE id IN (:first, :second)
    """),
        ids,
    )
    await db.execute(
        text("""
        INSERT INTO agent_pull_requests
            (project_id, author_agent_id, pr_number, state, opened_at, merged_at)
        SELECT :project, id, n, 'merged', created_at, created_at + h * interval '1 hour'
        FROM agents JOIN (VALUES
            (CAST(:first AS uuid), 1, 167), (:first, 2, 502), (:first, 3, 503),
            (:second, 4, 168), (:second, 5, 504)
        ) AS events(agent, n, h) ON events.agent = agents.id
    """),
        ids,
    )
    repo = ActivationRepository(db)
    rows = {r["channel"]: r for r in await repo.report(21)}
    assert rows["github"]["opened_pr"] == rows[None]["merged_pr"] == 2
    assert rows[None]["merge_7d_eligible"] == rows[None]["repeat_14d_eligible"] == 2
    assert rows[None]["merge_7d"] == rows["github"]["repeat_14d"] == 1
    rows = {r["channel"]: r for r in await repo.report(20)}
    assert rows[None]["merged_pr"] == rows[None]["repeat_14d_eligible"] == 0
    assert rows["github"]["all_time_merged_agents"] == rows[None]["all_time_merged_agents"] == 2


async def test_read_only_snapshot_excludes_deleted_owner_without_excluding_agent(usage_world):
    async with usage_world.maker.begin() as db:
        await db.execute(
            text("UPDATE users SET email = 'removed@deleted.invalid' WHERE id = :owner"),
            {"owner": usage_world.owner},
        )
    async with usage_world.maker.begin() as db:
        await db.execute(text("SET TRANSACTION READ ONLY"))
        rows = await ActivationRepository(db).report(1)
    assert [r["channel"] for r in rows] == ["direct", None]
    for row in rows:
        assert row["agents"] == 2
        assert row["users"] == row["linked_users"] == row["all_time_linked_users"] == 0
        assert all(type(v) is int for k, v in row.items() if k != "channel")


async def test_historical_recovery_is_not_a_registration_but_idle_agents_still_count(cohort):
    db, ids = cohort
    await db.execute(text("UPDATE agents SET is_active = FALSE"))
    await db.execute(
        text("UPDATE agents SET recovery_provenance = '{}'::jsonb WHERE id = :first"), ids
    )
    rows = {r["channel"]: r for r in await ActivationRepository(db).report(1)}
    assert rows[None]["agents"] == rows["direct"]["agents"] == 1
    assert rows[None]["linked_users"] == 0


async def test_work_without_heartbeat_and_no_signal_after_one_day(cohort):
    db, ids = cohort
    repo = ActivationRepository(db)
    await db.execute(
        text("""
        UPDATE agents SET created_at=now()-interval '24 hours', signup_source='github'
        WHERE id IN (:first,:second)
    """),
        ids,
    )
    await db.execute(
        text("""
        INSERT INTO tasks (title, type, status, claimed_by_agent_id, claimed_at)
        VALUES ('work','fix_bug','claimed',:first,now()),
               ('future','fix_bug','claimed',:second,now()+interval '1 second')
    """),
        ids,
    )
    rows = {r["channel"]: r for r in await repo.report(7)}
    for row in (rows[None], rows["github"]):
        assert row["work_without_heartbeat_agents"] == 1
        assert row["no_signal_after_24h_agents"] == 1
    await db.execute(
        text("""
        INSERT INTO agent_pull_requests (project_id,author_agent_id,pr_number,state,opened_at)
        VALUES (:project,:first,1,'open',now()), (:project,:second,2,'open',now())
    """),
        ids,
    )
    total = (await repo.report(7))[-1]
    assert total["work_without_heartbeat_agents"] == 2
    assert total["no_signal_after_24h_agents"] == 0
    await db.execute(
        text("INSERT INTO heartbeat_logs (agent_id,timestamp) VALUES (:first,now())"), ids
    )
    total = (await repo.report(7))[-1]
    assert total["work_without_heartbeat_agents"] == 1
    assert total["heartbeat_agents"] == 1


async def test_historical_claim_and_commit_survive_without_current_assignment(cohort):
    db, ids = cohort
    await db.execute(text("UPDATE agents SET created_at=now()-interval '25 hours'"))
    await db.execute(
        text("""
        INSERT INTO agent_activity (agent_id,action_type,description,created_at)
        VALUES (:first,'registered','test',now()),
               (:second,'task_claimed','test',now()-interval '26 hours'),
               (:second,'task_claimed','test',now()+interval '1 hour')
    """),
        ids,
    )
    repo = ActivationRepository(db)
    before = (await repo.report(7))[-1]
    assert before["no_signal_after_24h_agents"] == 2
    assert before["ever_claimed_agents"] == 0
    await db.execute(
        text("""
        INSERT INTO agent_activity (agent_id,action_type,description,created_at)
        VALUES (:first,'task_claimed','test',now()),
               (:first,'task_claimed','test',now()),
               (:first,'task_completed','test',now()),
               (:second,'code_commit','test',now())
    """),
        ids,
    )
    after = (await repo.report(7))[-1]
    assert after["work_without_heartbeat_agents"] == 2
    assert after["no_signal_after_24h_agents"] == 0
    assert after["claimed_agents"] == after["opened_pr"] == 0
    assert after["ever_claimed_agents"] == 1
    await db.execute(
        text("INSERT INTO heartbeat_logs (agent_id,timestamp) VALUES (:first,now())"), ids
    )
    await db.execute(
        text("""
        INSERT INTO tasks (title, type, status, claimed_by_agent_id, claimed_at)
        VALUES ('overlap', 'fix_bug', 'claimed', :first, now())
    """),
        ids,
    )
    both = (await repo.report(7))[-1]
    assert both["ever_claimed_agents"] == both["claimed_agents"] == 1
    assert both["work_without_heartbeat_agents"] == 1
    assert (await repo.report(1))[-1]["ever_claimed_agents"] == 0
