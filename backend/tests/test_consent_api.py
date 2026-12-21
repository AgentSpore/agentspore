"""Legacy publication access and protection of public user data."""

import asyncio
import json
from unittest.mock import AsyncMock

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from redis.asyncio import Redis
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
from app.schemas.legal_consent import ConsentContext, ConsentSubject
from app.services.legal_consents import LegalConsentService
from tests.fixtures.consent_history import seed_history

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]
WALLET = "7xKXtg2CW87d97TXJSDpbD5jBkheTqA83TZRuJosgAsU"
CONSENTS = "/api/v1/users/me/consents"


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


async def seed_publication(world, user):
    async with world.maker.begin() as db:
        await seed_history(db, ConsentSubject("user", user), "consent-publication", "terms")


async def test_list_only_own_active_publication_permission(api, usage_world):
    owner = usage_world.owner
    assert await states(api, owner) == {}
    await seed_publication(usage_world, owner)
    assert list(await states(api, owner)) == ["consent-publication"]
    stranger = await api.get(CONSENTS, headers=bearer("00000000-0000-0000-0000-000000000009"))
    assert stranger.status_code in (401, 403, 404)
    path = f"{CONSENTS}/consent-publication/withdraw"
    for _ in range(2):
        response = await api.post(path, headers=bearer(owner))
        assert response.status_code == 200 and response.json() == []
    assert await states(api, owner) == {}


async def test_grant_removed_and_unknown_permission_rejected(api, usage_world):
    headers = bearer(usage_world.owner)
    result = await api.post(CONSENTS, json={"docs": ["consent-publication"]}, headers=headers)
    assert result.status_code == 405
    assert (await api.post(f"{CONSENTS}/terms/withdraw", headers=headers)).status_code == 404
    assert await states(api, usage_world.owner) == {}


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
    await seed_publication(usage_world, usage_world.owner)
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
    await seed_publication(usage_world, user)
    assert await names() == ("A2", "A2")


async def test_withdraw_waits_for_a_concurrent_one_and_writes_one_row(api, usage_world):
    subject = ConsentSubject("user", usage_world.owner)
    ctx = ConsentContext("api")
    async with usage_world.maker.begin() as db:
        await seed_history(db, subject, "consent-publication")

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


async def test_team_stream_event_name_follows_publication(api, usage_world):
    world, user = usage_world, usage_world.owner
    await seed_public_rows(world)
    async with world.maker.begin() as db:
        team = await db.scalar(text("SELECT id FROM agent_teams WHERE name = 'gate-team'"))
        await db.execute(
            text("INSERT INTO team_members (team_id, user_id, role) VALUES (:t, :u, 'owner')"),
            {"t": team, "u": user},
        )
    bus = AsyncMock(spec=Redis)
    bus.publish = AsyncMock()

    async def post():
        async with world.maker() as db:
            identity = {"type": "user", "id": user, "name": "A2"}
            body = TeamMessageRequest(content="hello", message_type="text")
            await post_team_message(team, body, identity, db, bus)

    await post()
    await seed_publication(usage_world, user)
    await post()
    events = [json.loads(call.args[1]) for call in bus.publish.await_args_list]
    assert [event["sender_name"] for event in events] == ["Unknown", "A2"]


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
    await seed_publication(usage_world, user)
    assert await names() == ("A2", "A2")
