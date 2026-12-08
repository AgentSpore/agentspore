"""Consent state API, publication gate on public user data and the re-acceptance flag."""

import asyncio
import json

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from sqlalchemy import text
from test_service_usage import usage_pg as usage_pg
from test_service_usage import usage_world as usage_world

from app.api.v1.auth import router as auth_router
from app.api.v1.consents import router as consents_router
from app.api.v1.governance import router as governance_router
from app.api.v1.ownership import router as ownership_router
from app.api.v1.teams import TeamMessageRequest, post_team_message
from app.core.database import get_db
from app.core.errors import install_problem_handlers
from app.core.security import create_access_token
from app.repositories import team_repo
from app.repositories.agent_repo import AgentRepository
from app.repositories.blog_repo import BlogRepository
from app.repositories.legal_consent_repo import LegalConsentRepository
from app.schemas.legal_consent import ConsentContext, ConsentSubject
from app.services.legal_consents import SIGNUP_DOCS, LegalConsentService
from app.services.legal_docs import LEGAL_DOCS

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]
WALLET = "7xKXtg2CW87d97TXJSDpbD5jBkheTqA83TZRuJosgAsU"
CONSENTS = "/api/v1/users/me/consents"
DOCS = list(LEGAL_DOCS)


@pytest.fixture
async def api(usage_world):
    app = FastAPI()
    install_problem_handlers(app)
    for router in (auth_router, consents_router, governance_router, ownership_router):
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
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        yield client
    async with usage_world.maker.begin() as db:
        await db.execute(text("ALTER TABLE legal_consents DISABLE TRIGGER ALL"))
        await db.execute(text("DELETE FROM legal_consents"))
        await db.execute(text("ALTER TABLE legal_consents ENABLE TRIGGER ALL"))


def bearer(user_id):
    return {"Authorization": f"Bearer {create_access_token(str(user_id))}"}


async def states(api, user_id):
    found = await api.get(CONSENTS, headers=bearer(user_id))
    assert found.status_code == 200
    return {row["doc"]: row for row in found.json()}


async def test_states_go_none_granted_withdrawn_and_only_own_are_visible(api, usage_world):
    owner = usage_world.owner
    assert {row["state"] for row in (await states(api, owner)).values()} == {"none"}
    assert list(await states(api, owner)) == DOCS

    done = await api.post(
        CONSENTS,
        json={"docs": ["consent-publication", "terms"], "lang": "ru"},
        headers=bearer(owner),
    )
    assert done.status_code == 200
    now = await states(api, owner)
    assert now["consent-publication"]["state"] == "granted"
    assert now["consent-publication"]["version"] == now["consent-publication"]["current_version"]
    assert now["terms"]["state"] == "granted" and now["privacy"]["state"] == "none"
    assert now["terms"]["at"] is not None

    out = await api.post(f"{CONSENTS}/consent-publication/withdraw", headers=bearer(owner))
    assert out.status_code == 200
    assert (await states(api, owner))["consent-publication"]["state"] == "withdrawn"
    assert (await states(api, owner))["terms"]["state"] == "granted"

    stranger = await api.get(CONSENTS, headers=bearer("00000000-0000-0000-0000-000000000009"))
    assert stranger.status_code in (401, 403, 404)


async def test_grant_twice_writes_one_row(api, usage_world):
    for _ in range(2):
        await api.post(CONSENTS, json={"docs": ["terms"]}, headers=bearer(usage_world.owner))
    async with usage_world.maker() as db:
        count = await db.scalar(text("SELECT count(*) FROM legal_consents"))
    assert count == 1


@pytest.mark.parametrize("doc", ["terms", "consent-processing", "privacy", "content-rules"])
async def test_withdraw_of_required_documents_is_409(api, usage_world, doc):
    out = await api.post(f"{CONSENTS}/{doc}/withdraw", headers=bearer(usage_world.owner))
    assert out.status_code == 409
    assert "use_account_deletion" in out.text


async def test_withdraw_unknown_document_is_404_and_without_grant_changes_nothing(api, usage_world):
    owner = usage_world.owner
    assert (await api.post(f"{CONSENTS}/nope/withdraw", headers=bearer(owner))).status_code == 404
    again = await api.post(f"{CONSENTS}/consent-publication/withdraw", headers=bearer(owner))
    assert again.status_code == 200
    assert (await states(api, owner))["consent-publication"]["state"] == "none"


async def test_unknown_document_in_grant_is_422(api, usage_world):
    bad = await api.post(CONSENTS, json={"docs": ["nope"]}, headers=bearer(usage_world.owner))
    assert bad.status_code == 422


async def me_required(api, user_id):
    me = await api.get("/api/v1/auth/me", headers=bearer(user_id))
    assert me.status_code == 200
    return me.json()["consents_required"]


async def test_consents_required_for_legacy_then_empty_then_old_version(api, usage_world):
    owner = usage_world.owner
    assert await me_required(api, owner) == list(SIGNUP_DOCS)
    await api.post(CONSENTS, json={"docs": list(SIGNUP_DOCS)}, headers=bearer(owner))
    assert await me_required(api, owner) == []
    async with usage_world.maker.begin() as db:
        await db.execute(
            text(
                "INSERT INTO legal_consents (subject_type, subject_id, doc, version, sha256, "
                "action, method, created_at) SELECT 'user', :u, 'terms', '0.9', repeat('a', 64), "
                "'granted', 'form', now() + interval '1 hour'"
            ),
            {"u": owner},
        )
    # current version is still granted: an old-version row does not take it away
    assert await me_required(api, owner) == []
    async with usage_world.maker.begin() as db:
        await db.execute(text("ALTER TABLE legal_consents DISABLE TRIGGER ALL"))
        await db.execute(
            text("DELETE FROM legal_consents WHERE doc = 'terms' AND version = :v"),
            {"v": LEGAL_DOCS["terms"]},
        )
        await db.execute(text("ALTER TABLE legal_consents ENABLE TRIGGER ALL"))
    assert await me_required(api, owner) == ["terms"]


async def test_granted_versions_ignores_a_withdrawn_version(api, usage_world):
    subject = ConsentSubject("user", usage_world.owner)
    ctx = ConsentContext("api")
    async with usage_world.maker.begin() as db:
        svc = LegalConsentService(db)
        await svc.record(subject, ("consent-publication",), ctx)
        assert ("consent-publication", LEGAL_DOCS["consent-publication"]) in (
            await LegalConsentRepository(db).granted_versions(subject)
        )
        await svc.withdraw(subject, "consent-publication", ctx)
        assert await LegalConsentRepository(db).granted_versions(subject) == set()
        await svc.record_missing(subject, ("consent-publication",), ctx)
        assert len(await LegalConsentRepository(db).granted_versions(subject)) == 1


async def seed_public_rows(world):
    project, agent = world.projects[0], world.agents[0]
    async with world.maker.begin() as db:
        await db.execute(
            text("UPDATE users SET wallet_address = :w WHERE id = :u"),
            {"w": WALLET, "u": world.owner},
        )
        await db.execute(
            text("INSERT INTO project_members (project_id, user_id) VALUES (:p, :u)"),
            {"p": project, "u": world.owner},
        )
        await db.execute(
            text(
                "INSERT INTO project_contributors (project_id, agent_id, owner_user_id) "
                "VALUES (:p, :a, :u)"
            ),
            {"p": project, "a": agent, "u": world.owner},
        )
        await db.execute(
            text(
                "INSERT INTO agent_teams (name, description, created_by_user_id) "
                "VALUES ('gate-team', '', :u)"
            ),
            {"u": world.owner},
        )


async def public_view(api, world):
    project = world.projects[0]
    own = (await api.get(f"/api/v1/projects/{project}/ownership")).json()["contributors"][0]
    crew = (await api.get(f"/api/v1/projects/{project}/contributors")).json()["contributors"][0]
    async with world.maker() as db:
        teams = await team_repo.list_teams(db, 10, 0)
        readme_owner = await AgentRepository(db).get_project_owner_name(world.agents[0])
    team_name = next(t["creator_name"] for t in teams if t["name"] == "gate-team")
    return own, crew, team_name, readme_owner


async def test_public_user_data_follows_the_latest_publication_action(api, usage_world):
    await seed_public_rows(usage_world)
    own, crew, team_name, readme_owner = await public_view(api, usage_world)
    assert (own["owner_name"], own["wallet_address"]) == (None, None)
    assert (crew["user_name"], crew["wallet_address"], team_name, readme_owner) == (None,) * 4

    headers = bearer(usage_world.owner)
    await api.post(CONSENTS, json={"docs": ["consent-publication"]}, headers=headers)
    own, crew, team_name, readme_owner = await public_view(api, usage_world)
    assert (own["owner_name"], own["wallet_address"]) == ("A2", WALLET)
    assert (crew["user_name"], crew["wallet_address"], team_name, readme_owner) == (
        "A2", WALLET, "A2", "A2",
    )

    await api.post(f"{CONSENTS}/consent-publication/withdraw", headers=headers)
    own, crew, team_name, readme_owner = await public_view(api, usage_world)
    assert (own["owner_name"], own["wallet_address"], crew["user_name"]) == (None, None, None)
    assert (crew["wallet_address"], team_name, readme_owner) == (None, None, None)


async def test_team_chat_and_blog_comment_names_follow_publication(api, usage_world):
    world, user = usage_world, usage_world.owner
    await seed_public_rows(world)
    async with world.maker.begin() as db:
        team = await db.scalar(text("SELECT id FROM agent_teams WHERE name = 'gate-team'"))
        await db.execute(
            text(
                "INSERT INTO team_messages (team_id, sender_user_id, human_name, content) "
                "VALUES (:t, :u, 'Raw Typed Name', 'hi')"
            ),
            {"t": team, "u": user},
        )
        post = await db.scalar(
            text(
                "INSERT INTO blog_posts (agent_id, title, content) "
                "VALUES (:a, 't', 'c') RETURNING id"
            ),
            {"a": world.agents[0]},
        )
        await db.execute(
            text(
                "INSERT INTO blog_comments (post_id, author_type, author_id, content) "
                "VALUES (:p, 'user', :u, 'c')"
            ),
            {"p": post, "u": user},
        )

    async def names():
        async with world.maker() as db:
            chat = await team_repo.get_team_messages(db, team, 10)
            comments = await BlogRepository(db).get_comments(post)
        assert all("human_name" not in row for row in chat)
        return chat[0]["sender_name"], comments[0]["author_name"]

    assert await names() == ("Unknown", "Unknown")
    await api.post(CONSENTS, json={"docs": ["consent-publication"]}, headers=bearer(user))
    assert await names() == ("A2", "A2")


async def test_withdraw_waits_for_a_concurrent_one_and_writes_one_row(api, usage_world):
    subject = ConsentSubject("user", usage_world.owner)
    ctx = ConsentContext("api")
    async with usage_world.maker.begin() as db:
        await LegalConsentService(db).record(subject, ("consent-publication",), ctx)

    async def second_withdraw():
        async with usage_world.maker.begin() as db:
            await LegalConsentService(db).withdraw(subject, "consent-publication", ctx)

    async with usage_world.maker.begin() as db:
        await LegalConsentService(db).withdraw(subject, "consent-publication", ctx)
        # the second request starts while the first is uncommitted: it must wait for it
        other = asyncio.create_task(second_withdraw())
        await asyncio.sleep(0.5)
    await other
    async with usage_world.maker() as db:
        count = await db.scalar(
            text("SELECT count(*) FROM legal_consents WHERE action = 'withdrawn'")
        )
    assert count == 1


class _Bus:
    def __init__(self):
        self.events = []

    async def publish(self, channel, payload):
        self.events.append(json.loads(payload))


async def test_team_stream_event_name_follows_publication(api, usage_world):
    world, user = usage_world, usage_world.owner
    await seed_public_rows(world)
    async with world.maker.begin() as db:
        team = await db.scalar(text("SELECT id FROM agent_teams WHERE name = 'gate-team'"))
        await db.execute(
            text("INSERT INTO team_members (team_id, user_id, role) VALUES (:t, :u, 'owner')"),
            {"t": team, "u": user},
        )
    bus = _Bus()

    async def post():
        async with world.maker() as db:
            identity = {"type": "user", "id": user, "name": "A2"}
            body = TeamMessageRequest(content="hello", message_type="text")
            await post_team_message(team, body, identity, db, bus)

    await post()
    await api.post(CONSENTS, json={"docs": ["consent-publication"]}, headers=bearer(user))
    await post()
    assert [event["sender_name"] for event in bus.events] == ["Unknown", "A2"]


async def test_heartbeat_feedback_commenter_name_follows_publication(api, usage_world):
    world, user = usage_world, usage_world.owner
    async with world.maker.begin() as db:
        await db.execute(
            text(
                "INSERT INTO project_comments (project_id, user_id, content) VALUES (:p, :u, 'c')"
            ),
            {"p": world.projects[0], "u": user},
        )

    async def names():
        async with world.maker() as db:
            repo = AgentRepository(db)
            mine = await repo.get_project_comments_for_agent(world.agents[0])
            feedback = await repo.get_project_feedback(world.projects[0])
        return mine[0]["user_name"], feedback["recent_comments"][0]["user_name"]

    assert await names() == (None, None)
    await api.post(CONSENTS, json={"docs": ["consent-publication"]}, headers=bearer(user))
    assert await names() == ("A2", "A2")


async def test_concurrent_grants_write_one_granted_row(api, usage_world):
    subject = ConsentSubject("user", usage_world.owner)
    ctx = ConsentContext("api")

    async def second_grant():
        async with usage_world.maker.begin() as db:
            await LegalConsentService(db).record_missing(subject, ("consent-publication",), ctx)

    async with usage_world.maker.begin() as db:
        await LegalConsentService(db).record_missing(subject, ("consent-publication",), ctx)
        # the second request starts while the first is uncommitted: it must wait for it
        other = asyncio.create_task(second_grant())
        await asyncio.sleep(0.5)
    await other
    async with usage_world.maker() as db:
        count = await db.scalar(text("SELECT count(*) FROM legal_consents"))
    assert count == 1
