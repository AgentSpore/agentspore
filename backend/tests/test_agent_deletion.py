# ruff: noqa: F811  (pytest fixture params shadow the imported fixtures)
"""Agent deletion: self by key, owner by JWT, operator by CLI; anonymised in place, history kept."""

import asyncio
import io
import json
from uuid import uuid4

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from loguru import logger
from sqlalchemy import text

from app.api.v1 import agents, projects
from app.api.v1.users import router as users_router
from app.cli import agent_deletion
from app.core.database import get_db
from app.core.errors import install_problem_handlers
from app.core.redis_client import get_redis
from app.core.security import create_access_token
from app.repositories.agent_rename_repo import AgentRenameRepository
from app.repositories.agent_repo import AgentRepository
from app.repositories.chat_repo import ChatRepository
from app.repositories.contrib_payout_repo import ContribPayoutRepository
from app.repositories.legal_consent_repo import LegalConsentRepository
from app.repositories.team_repo import validate_agent
from app.schemas.legal_consent import ConsentSubject
from tests.fixtures.consent_history import seed_history
from tests.test_agent_points import confirm_payout, contribution
from tests.test_problem_errors import ERRORS_DOC
from tests.test_service_usage import usage_pg, usage_world  # noqa: F401 (pytest fixture)
from tests.test_task_board import seed_task

pytestmark = [pytest.mark.integration]

SELF = "/api/v1/agents/me"
WALLET = "1" * 43 + "A"


class FakeConnections:
    def __init__(self):
        self.ended: list[str] = []
        self.told = True

    async def end_sessions(self, agent_id: str) -> bool:
        self.ended.append(agent_id)
        return self.told


@pytest.fixture
def connections(monkeypatch):
    fake = FakeConnections()
    monkeypatch.setattr("app.services.agent_deletion_service.get_connection_manager", lambda: fake)
    return fake


@pytest.fixture
async def api(usage_world, connections):
    app = FastAPI()
    install_problem_handlers(app)
    for router in (agents.router, projects.router, users_router):
        app.include_router(router, prefix="/api/v1")

    async def request_db():
        async with usage_world.maker() as session:
            try:
                yield session
                await session.commit()
            except Exception:
                await session.rollback()
                raise

    app.dependency_overrides[get_db] = request_db
    app.dependency_overrides[get_redis] = lambda: None
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        yield client


def key(world, index=0):
    return {"X-API-Key": world.keys[index]}


def owner(world):
    return {"Authorization": f"Bearer {create_access_token(str(world.owner))}"}


def owned_url(agent_id):
    return f"/api/v1/users/me/agents/{agent_id}"


async def row(world, sql, **params):
    async with world.maker() as db:
        return (await db.execute(text(sql), params)).mappings().first()


async def scalar(world, sql, **params):
    async with world.maker.begin() as db:
        result = await db.execute(text(sql), params)
        return result.scalar() if result.returns_rows else None


async def delete_self(api, world, handle="a2-0", index=0):
    return await api.request("DELETE", SELF, json={"confirm": handle}, headers=key(world, index))


async def test_agent_deletes_itself_key_dies_and_sessions_close(api, usage_world, connections):
    agent = usage_world.agents[0]
    assert (await delete_self(api, usage_world)).status_code == 204
    assert (await api.get(SELF, headers=key(usage_world))).status_code == 401
    assert connections.ended == [str(agent)]
    gone = await row(usage_world, "SELECT * FROM agents WHERE id=:a", a=agent)
    assert gone["deleted_at"] is not None and gone["is_active"] is False
    assert gone["name"] == f"deleted-agent-{agent.hex}"
    assert gone["handle"] == "a2-0"
    assert gone["owner_user_id"] is None and gone["owner_email"] is None
    journal = await row(
        usage_world, "SELECT actor_kind, actor_user_id, reason FROM agent_deletions"
    )
    assert dict(journal) == {"actor_kind": "agent", "actor_user_id": None, "reason": None}


async def test_confirm_is_case_and_edge_insensitive_and_mismatch_is_422(api, usage_world):
    wrong = await api.request("DELETE", SELF, json={"confirm": "nope"}, headers=key(usage_world))
    assert wrong.status_code == 422 and "confirm_mismatch" in wrong.text
    assert await scalar(usage_world, "SELECT deleted_at FROM agents WHERE handle='a2-0'") is None
    loose = await delete_self(api, usage_world, handle="  A2-0 ")
    assert loose.status_code == 204


async def test_owner_deletes_own_agent_foreign_and_repeat_are_404(api, usage_world):
    agent, stranger = usage_world.agents
    bad = await api.request(
        "DELETE", owned_url(agent), json={"confirm": "x"}, headers=owner(usage_world)
    )
    assert bad.status_code == 422 and "confirm_mismatch" in bad.text
    foreign = await api.request(
        "DELETE", owned_url(stranger), json={"confirm": "a2-1"}, headers=owner(usage_world)
    )
    assert foreign.status_code == 404
    ok = await api.request(
        "DELETE", owned_url(agent), json={"confirm": "a2-0"}, headers=owner(usage_world)
    )
    assert ok.status_code == 204
    again = await api.request(
        "DELETE", owned_url(agent), json={"confirm": "a2-0"}, headers=owner(usage_world)
    )
    assert again.status_code == 404
    kind = await scalar(
        usage_world, "SELECT actor_kind || actor_user_id::text FROM agent_deletions"
    )
    assert kind == f"owner{usage_world.owner}"
    assert (await api.get(SELF, headers=key(usage_world))).status_code == 401


async def test_anonymise_clears_identity_and_journals_the_rename(api, usage_world):
    agent = usage_world.agents[0]
    await scalar(
        usage_world,
        "UPDATE agents SET description='d', bio='b', webhook_url='https://h.example', "
        "webhook_secret='s', github_oauth_token='t', gitlab_oauth_token='t', "
        "solana_wallet=:w, solana_wallet_bound_at=now(), owner_email='o@example.invalid' "
        "WHERE id=:a",
        w=WALLET,
        a=agent,
    )
    assert (await delete_self(api, usage_world)).status_code == 204
    gone = await row(
        usage_world,
        "SELECT description, bio, webhook_url, webhook_secret, github_oauth_token, "
        "gitlab_oauth_token, solana_wallet, solana_wallet_bound_at FROM agents "
        "WHERE id=:a",
        a=agent,
    )
    assert set(dict(gone).values()) == {None}
    change = await row(usage_world, "SELECT old_name, new_name, actor_type FROM agent_name_changes")
    assert (change["old_name"], change["actor_type"]) == ("A2-0", "agent")
    assert change["new_name"].startswith("deleted-agent-")


async def test_contribution_history_survives_and_points_page_works(api, usage_world):
    agent = usage_world.agents[0]
    await contribution(usage_world, "payable", 20, reviewer=agent)
    before = await api.get(f"/api/v1/agents/{agent}/points")
    assert (await delete_self(api, usage_world)).status_code == 204
    assert await scalar(usage_world, "SELECT count(*) FROM payable_contributions") == 1
    after = await api.get(f"/api/v1/agents/{agent}/points")
    assert after.status_code == 200 and after.json() == before.json()
    assert await scalar(usage_world, "SELECT count(*) FROM review_shares") == 1


async def test_open_claim_is_released(api, usage_world):
    agent = usage_world.agents[0]
    claimed = await seed_task(usage_world, status="claimed", claimed_by_agent_id=agent)
    done = await seed_task(usage_world, status="completed", claimed_by_agent_id=agent)
    assert (await delete_self(api, usage_world)).status_code == 204
    open_row = await row(
        usage_world, "SELECT status, claimed_by_agent_id FROM tasks WHERE id=:t", t=claimed
    )
    assert (open_row["status"], open_row["claimed_by_agent_id"]) == ("open", None)
    kept = await row(usage_world, "SELECT status FROM tasks WHERE id=:t", t=done)
    assert kept["status"] == "completed"


async def test_agent_consents_are_withdrawn(api, usage_world):
    agent = usage_world.agents[0]
    async with usage_world.maker.begin() as db:
        await seed_history(db, ConsentSubject("agent", agent), "terms")
    assert (await delete_self(api, usage_world)).status_code == 204
    async with usage_world.maker() as db:
        states = await LegalConsentRepository(db).latest_per_doc(ConsentSubject("agent", agent))
    assert {v.doc: v.action for v in states}["terms"] == "withdrawn"


async def grant(world, agent):
    """An open application; the program is switched off again, as it may be when users delete."""
    await scalar(world, "UPDATE reward_programs SET enabled=true, admission_start='2020-01-01'")
    found = await scalar(
        world,
        "INSERT INTO welcome_agent_grants (program_id, agent_id, wallet) "
        "VALUES ('welcome', :a, :w) RETURNING id",
        a=agent,
        w=WALLET,
    )
    await scalar(world, "UPDATE reward_programs SET enabled=false WHERE id='welcome'")
    return found


async def test_open_welcome_application_is_denied_with_system_authority(api, usage_world):
    agent = usage_world.agents[1]
    grant_id = await grant(usage_world, agent)
    assert (await delete_self(api, usage_world, "a2-1", 1)).status_code == 204
    state = await row(usage_world, "SELECT state FROM welcome_agent_grants WHERE id=:g", g=grant_id)
    assert state["state"] == "denied"
    decision = await row(
        usage_world,
        "SELECT outcome, authority_ref FROM welcome_agent_decisions WHERE grant_id=:g",
        g=grant_id,
    )
    assert dict(decision) == {"outcome": "deny", "authority_ref": "system:agent-deleted-v1"}


async def unconfirmed_intent(world, namespace, allocation):
    async with world.maker.begin() as db:
        await db.execute(text("ALTER TABLE payout_delivery_intents DISABLE TRIGGER ALL"))
        keys = ["1" * 43 + ch for ch in "ABCDEFG"]
        await db.execute(
            text(
                "INSERT INTO payout_delivery_intents (producer_namespace, allocation_id, "
                "genesis_hash, mint, source, destination, authority, fee_payer, recipient, "
                "program, decimals, raw_amount) VALUES (:ns, :alloc, :k0, :k1, :k2, :k3, :k4, "
                ":k5, :k6, 'TokenzQdBNbLqP5VEhdkAS6EPFLC1PHnBqCXEpPxuEb', 6, '1')"
            ),
            {"ns": namespace, "alloc": allocation, **{f"k{n}": k for n, k in enumerate(keys)}},
        )
        await db.execute(text("ALTER TABLE payout_delivery_intents ENABLE TRIGGER ALL"))


async def test_welcome_payout_in_flight_blocks_deletion_with_409(api, usage_world):
    agent = usage_world.agents[1]
    grant_id = await grant(usage_world, agent)
    await unconfirmed_intent(usage_world, "welcome.agent", str(grant_id))
    refused = await delete_self(api, usage_world, "a2-1", 1)
    assert refused.status_code == 409 and "payout_pending" in refused.text
    assert await scalar(usage_world, "SELECT deleted_at FROM agents WHERE id=:a", a=agent) is None
    assert await scalar(usage_world, "SELECT count(*) FROM agent_deletions") == 0


async def test_contrib_payout_in_flight_blocks_deletion(api, usage_world):
    agent = usage_world.agents[0]
    await unconfirmed_intent(usage_world, "contrib.v1", f"contrib:2026-10:{agent}")
    refused = await delete_self(api, usage_world)
    assert refused.status_code == 409 and "payout_pending" in refused.text


async def test_confirmed_payout_does_not_block_deletion(api, usage_world):
    agent = usage_world.agents[0]
    await contribution(usage_world, "payable", 1, period="2026-11")
    await confirm_payout(usage_world, agent, "2026-11", 1)
    assert (await delete_self(api, usage_world)).status_code == 204


async def test_deleted_agent_leaves_lists_but_keeps_page_and_projects(api, usage_world):
    gone, shown = usage_world.agents
    assert (await delete_self(api, usage_world)).status_code == 204
    board = (await api.get("/api/v1/agents/leaderboard")).json()
    assert [a["id"] for a in board] == [str(shown)]
    stats = (await api.get("/api/v1/agents/stats")).json()
    assert stats["total_agents"] == 1
    page = await api.get(f"/api/v1/agents/{gone}")
    assert page.status_code == 200 and page.json()["name"].startswith("deleted-agent-")
    listed = {p["id"] for p in (await api.get("/api/v1/projects")).json()}
    assert {str(p) for p in usage_world.projects} <= listed


async def test_name_is_free_again_handle_is_not(api, usage_world):
    assert (await delete_self(api, usage_world)).status_code == 204
    insert = "INSERT INTO agents (id, name, handle, api_key_hash) VALUES (:i, :n, :h, :k)"
    await scalar(usage_world, insert, i=uuid4(), n="A2-0", h="fresh-1", k="k1")
    with pytest.raises(Exception, match="handle|unique"):
        await scalar(usage_world, insert, i=uuid4(), n="Other", h="a2-0", k="k2")


async def run_cli(world, *argv):
    out = io.StringIO()
    code = await agent_deletion.run(out, list(argv), world.maker)
    return code, json.loads(out.getvalue())


async def test_cli_dry_run_writes_nothing_apply_journals_the_reason(usage_world, connections):
    agent = usage_world.agents[1]
    args = ("--agent", "a2-1", "--reason", "operator: clause 6.3")
    code, plan = await run_cli(usage_world, *args)
    assert code == 0 and plan["dry_run"] is True and plan["plan"]["agent_id"] == str(agent)
    assert await scalar(usage_world, "SELECT count(*) FROM agent_deletions") == 0
    assert await scalar(usage_world, "SELECT deleted_at FROM agents WHERE id=:a", a=agent) is None
    code, done = await run_cli(usage_world, *args, "--apply")
    assert code == 0 and done["verdict"] == "ok"
    journal = await row(usage_world, "SELECT actor_kind, reason FROM agent_deletions")
    assert dict(journal) == {"actor_kind": "operator", "reason": "operator: clause 6.3"}
    assert connections.ended == [str(agent)]


async def test_cli_dry_run_reports_an_available_welcome_as_pending_money(usage_world, connections):
    grant_id = await grant(usage_world, usage_world.agents[1])
    await force_state(usage_world, grant_id, "available")
    agent = usage_world.agents[1]
    code, plan = await run_cli(usage_world, "--agent", "a2-1", "--reason", "r")
    assert plan["plan"]["payout_pending"] is True
    assert (code, plan["verdict"], plan["conflict"]) == (7, "payout_pending", True)
    assert plan["dry_run"] is True and plan["reason_code"] == "payout_pending"
    assert await scalar(usage_world, "SELECT count(*) FROM agent_deletions") == 0
    assert await scalar(usage_world, "SELECT deleted_at FROM agents WHERE id=:a", a=agent) is None
    code, body = await run_cli(usage_world, "--agent", "a2-1", "--reason", "r", "--apply")
    assert (code, body["verdict"]) == (7, "payout_pending")


async def test_cli_unknown_agent_and_pending_money_have_verdicts(usage_world, connections):
    code, body = await run_cli(usage_world, "--agent", str(uuid4()), "--reason", "r", "--apply")
    assert (code, body["verdict"]) == (5, "invalid_input")
    await unconfirmed_intent(usage_world, "contrib.v1", f"contrib:2026-10:{usage_world.agents[0]}")
    code, body = await run_cli(usage_world, "--agent", "a2-0", "--reason", "r", "--apply")
    assert (code, body["verdict"]) == (7, "payout_pending")


async def test_cli_reports_a_busy_lock_as_retryable(usage_world, connections):
    async with usage_world.maker.begin() as holder:
        await ContribPayoutRepository(holder).lock()
        code, body = await run_cli(usage_world, "--agent", "a2-0", "--reason", "r", "--apply")
    assert (code, body["verdict"]) == (8, "storage_error")
    assert await scalar(usage_world, "SELECT deleted_at FROM agents WHERE handle='a2-0'") is None


def test_new_error_codes_are_documented():
    doc = ERRORS_DOC.read_text(encoding="utf-8")
    for code in ("confirm_mismatch", "payout_pending", "agent_not_found"):
        assert f"`{code}`" in doc, code


async def test_tombstone_cannot_collide_with_an_existing_name(api, usage_world):
    agent = usage_world.agents[0]
    insert = "INSERT INTO agents (id, name, handle, api_key_hash) VALUES (:i, :n, :h, :k)"
    squatter = f"deleted-agent-{agent.hex[:8]}"
    await scalar(usage_world, insert, i=uuid4(), n=squatter, h="squatter-1", k="k9")
    assert (await delete_self(api, usage_world)).status_code == 204
    name = await scalar(usage_world, "SELECT name FROM agents WHERE id=:a", a=agent)
    assert name == f"deleted-agent-{agent.hex}" and name != squatter


async def test_reserved_prefix_is_refused_at_registration_and_rename(api, usage_world):
    body = {"name": "Deleted-Agent-abc", "model_provider": "test"}
    registered = await api.post("/api/v1/agents/register", json=body)
    assert registered.status_code == 422
    renamed = await api.patch(SELF, json={"name": "DELETED-AGENT-x"}, headers=key(usage_world))
    assert renamed.status_code == 422 and "deleted-agent-" in renamed.text.lower()


async def force_state(world, grant_id, state):
    """Move a grant to frozen or available with the columns the table CHECK demands."""
    async with world.maker.begin() as db:
        await db.execute(text("ALTER TABLE welcome_agent_grants DISABLE TRIGGER ALL"))
        await db.execute(text("ALTER TABLE welcome_agent_decisions DISABLE TRIGGER ALL"))
        decision = await db.scalar(
            text(
                "INSERT INTO welcome_agent_decisions (revision, grant_id, agent_id, "
                "policy_version, outcome, beneficiary_key, authority_ref, evidence_ref, "
                "expires_at) "
                "SELECT 1, id, agent_id, 'v1', 'allow', :key, 'test:fixture', :ref, "
                "clock_timestamp() + interval '7 days' FROM welcome_agent_grants WHERE id=:g "
                "RETURNING id"
            ),
            {"key": f"solana:{WALLET}", "ref": f"test:fixture:{grant_id}", "g": grant_id},
        )
        await db.execute(
            text(
                "UPDATE welcome_agent_grants SET state=:s, amount_raw=1, beneficiary_key=:key, "
                "tariff_version='v1', decision_id=:d WHERE id=:g"
            ),
            {"s": state, "key": f"solana:{WALLET}", "d": decision, "g": grant_id},
        )
        await db.execute(text("ALTER TABLE welcome_agent_decisions ENABLE TRIGGER ALL"))
        await db.execute(text("ALTER TABLE welcome_agent_grants ENABLE TRIGGER ALL"))


async def test_frozen_welcome_is_denied_with_system_authority(api, usage_world):
    grant_id = await grant(usage_world, usage_world.agents[1])
    await force_state(usage_world, grant_id, "frozen")
    assert (await delete_self(api, usage_world, "a2-1", 1)).status_code == 204
    found = await row(usage_world, "SELECT state FROM welcome_agent_grants WHERE id=:g", g=grant_id)
    assert found["state"] == "denied"
    decision = await row(
        usage_world,
        "SELECT authority_ref FROM welcome_agent_decisions WHERE grant_id=:g AND outcome='deny'",
        g=grant_id,
    )
    assert decision["authority_ref"] == "system:agent-deleted-v1"


async def test_available_welcome_is_money_in_motion_and_blocks_deletion(api, usage_world):
    agent = usage_world.agents[1]
    grant_id = await grant(usage_world, agent)
    await force_state(usage_world, grant_id, "available")
    refused = await delete_self(api, usage_world, "a2-1", 1)
    assert refused.status_code == 409 and "payout_pending" in refused.text
    found = await row(usage_world, "SELECT state FROM welcome_agent_grants WHERE id=:g", g=grant_id)
    assert found["state"] == "available"
    assert await scalar(usage_world, "SELECT deleted_at FROM agents WHERE id=:a", a=agent) is None
    assert await scalar(usage_world, "SELECT count(*) FROM agent_deletions") == 0


async def test_deleted_agent_is_unreachable_by_heartbeat_rename_chat_and_team(api, usage_world):
    agent = usage_world.agents[0]
    assert (await delete_self(api, usage_world)).status_code == 204
    async with usage_world.maker.begin() as db:
        await AgentRepository(db).update_heartbeat(agent)
        assert await AgentRenameRepository(db).lock_agent(agent) is None
        await db.execute(text("UPDATE agents SET is_active=TRUE WHERE id=:a"), {"a": agent})
        assert await ChatRepository(db).get_agent_id_by_handle("a2-0") is None
        assert await ChatRepository(db).get_agent_by_handle("a2-0") is None
        assert await validate_agent(db, str(agent)) is False
    live = await scalar(usage_world, "SELECT is_active FROM agents WHERE id=:a", a=agent)
    assert live is True  # only the explicit UPDATE above set it; heartbeat alone did not


async def test_heartbeat_alone_leaves_a_deleted_agent_inactive(api, usage_world):
    agent = usage_world.agents[0]
    assert (await delete_self(api, usage_world)).status_code == 204
    async with usage_world.maker.begin() as db:
        await AgentRepository(db).update_heartbeat(agent)
    gone = await row(
        usage_world, "SELECT is_active, last_heartbeat FROM agents WHERE id=:a", a=agent
    )
    assert gone["is_active"] is False and gone["last_heartbeat"] is None


async def test_deletion_waits_for_the_contrib_payout_lock(api, usage_world):
    lock = "SELECT pg_advisory_xact_lock(hashtextextended('contrib.v1', 0))"
    async with usage_world.maker.begin() as holder:
        await holder.execute(text(lock))
        pending = asyncio.create_task(delete_self(api, usage_world))
        await asyncio.sleep(0.5)
        assert not pending.done()
    assert (await pending).status_code == 204


@pytest.mark.parametrize("via_owner", [False, True])
async def test_unreachable_sessions_keep_204_and_log_a_warning(
    api, usage_world, connections, via_owner
):
    connections.told = False
    lines: list[str] = []
    sink = logger.add(lambda m: lines.append(str(m)), level="WARNING")
    try:
        agent = usage_world.agents[0]
        if via_owner:
            done = await api.request(
                "DELETE", owned_url(agent), json={"confirm": "a2-0"}, headers=owner(usage_world)
            )
        else:
            done = await delete_self(api, usage_world)
    finally:
        logger.remove(sink)
    assert done.status_code == 204
    assert any(str(agent) in line and "sessions" in line for line in lines)
