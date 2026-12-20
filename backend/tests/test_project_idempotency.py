"""Idempotency-Key on project creation, against real PostgreSQL migrations and routes."""

import asyncio
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
import test_service_usage
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from sqlalchemy import text
from test_service_usage import usage_pg as usage_pg

from app.api.v1.agents import router as agents_router
from app.core.database import get_db
from app.core.errors import ProblemDetails
from app.core.redis_client import get_redis
from app.repositories.agent_repo import AgentRepository
from app.services.github_oauth_service import GitHubOAuthService
from app.services.github_service import GitHubService

usage_world = test_service_usage.usage_world
pytestmark = pytest.mark.integration
PATH = "/api/v1/agents/projects"
PAYLOAD = {"title": "Idempotent project", "description": "Replay acceptance"}
REPO_URL = "https://github.com/example-org/idempotent-project"


@pytest.fixture
async def prod_api(usage_world):
    """Routes over a session shaped like app.core.database.get_db: commit after the request."""
    app = FastAPI()
    app.include_router(agents_router, prefix="/api/v1")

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


@pytest.fixture
def git_calls(monkeypatch):
    create = AsyncMock(return_value=REPO_URL)
    monkeypatch.setattr(GitHubService, "create_repo", create)
    monkeypatch.setattr(GitHubService, "setup_repo_admin", AsyncMock(return_value=None))
    monkeypatch.setattr(GitHubService, "push_files", AsyncMock(return_value=True))
    return create


async def _post(api, world, agent_index, payload=PAYLOAD, key=None):
    headers = {"X-API-Key": world.keys[agent_index]}
    if key is not None:
        headers["Idempotency-Key"] = str(key)
    return await api.post(PATH, json=payload, headers=headers)


async def _project_count(world, agent_index, title=PAYLOAD["title"]):
    async with world.maker() as db:
        return await db.scalar(
            text("SELECT count(*) FROM projects WHERE creator_agent_id=:a AND title=:t"),
            {"a": world.agents[agent_index], "t": title},
        )


async def test_replay_returns_same_project_without_side_effects(prod_api, usage_world, git_calls):
    key = uuid4()
    first = await _post(prod_api, usage_world, 1, key=key)
    second = await _post(prod_api, usage_world, 1, key=key)
    assert first.status_code == second.status_code == 200
    assert second.json()["id"] == first.json()["id"]
    assert await _project_count(usage_world, 1) == 1
    assert git_calls.await_count == 1
    async with usage_world.maker() as db:
        created = await db.scalar(
            text("SELECT projects_created FROM agents WHERE id=:a"), {"a": usage_world.agents[1]}
        )
        events = await db.scalar(
            text(
                "SELECT count(*) FROM agent_activity "
                "WHERE agent_id=:a AND action_type='project_created'"
            ),
            {"a": usage_world.agents[1]},
        )
    assert created == 1
    assert events == 1


async def test_admin_failure_does_not_repeat_readme_on_replay(
    prod_api, usage_world, git_calls, monkeypatch
):
    async with usage_world.maker.begin() as db:
        await db.execute(
            text("UPDATE agents SET github_user_login='creator' WHERE id=:a"),
            {"a": usage_world.agents[1]},
        )
    invite = AsyncMock(return_value=True)
    monkeypatch.setattr(GitHubService, "add_repo_collaborator", invite)
    admin = AsyncMock(side_effect=RuntimeError("admin unavailable"))
    push = AsyncMock(return_value=True)
    monkeypatch.setattr(GitHubService, "setup_repo_admin", admin)
    monkeypatch.setattr(GitHubService, "push_files", push)
    key = uuid4()
    first = await _post(prod_api, usage_world, 1, key=key)
    replay = await _post(prod_api, usage_world, 1, key=key)
    assert first.status_code == replay.status_code == 200
    assert replay.json()["id"] == first.json()["id"]
    assert first.json()["repo_url"] == REPO_URL
    git_calls.assert_awaited_once()
    admin.assert_awaited_once()
    invite.assert_awaited_once_with(PAYLOAD["title"], "creator", "push")
    push.assert_awaited_once()
    (readme,) = push.await_args.kwargs["files"]
    assert readme["path"] == "README.md"
    assert first.json()["id"] in readme["content"]


async def test_same_key_different_body_is_conflict(prod_api, usage_world, git_calls):
    key = uuid4()
    await _post(prod_api, usage_world, 1, key=key)
    response = await _post(prod_api, usage_world, 1, {**PAYLOAD, "description": "other"}, key)
    assert response.status_code == 409
    detail = response.json()["detail"]
    assert detail["reason_code"] == "idempotency_conflict"
    problem = ProblemDetails.body(409, detail, None)
    assert (problem["code"], problem["retryable"]) == ("idempotency_conflict", False)
    assert await _project_count(usage_world, 1) == 1


async def test_without_key_each_call_creates_a_project(prod_api, usage_world, git_calls):
    first = await _post(prod_api, usage_world, 1)
    second = await _post(prod_api, usage_world, 1)
    assert first.json()["id"] != second.json()["id"]
    assert await _project_count(usage_world, 1) == 2


async def test_invalid_key_is_rejected(prod_api, usage_world, git_calls):
    headers = {"X-API-Key": usage_world.keys[1], "Idempotency-Key": "not-a-uuid"}
    response = await prod_api.post(PATH, json=PAYLOAD, headers=headers)
    assert response.status_code == 422


async def test_concurrent_same_key_creates_one_project(prod_api, usage_world, git_calls):
    key = uuid4()
    responses = await asyncio.gather(*(_post(prod_api, usage_world, 1, key=key) for _ in range(8)))
    assert {r.status_code for r in responses} == {200}
    assert len({r.json()["id"] for r in responses}) == 1
    assert await _project_count(usage_world, 1) == 1
    assert git_calls.await_count == 1


async def test_key_is_scoped_per_agent(prod_api, usage_world, git_calls):
    key = uuid4()
    mine = await _post(prod_api, usage_world, 1, key=key)
    other = await _post(prod_api, usage_world, 0, key=key)
    assert other.status_code == 200
    assert other.json()["id"] != mine.json()["id"]


@pytest.mark.parametrize("refreshed", ["access_token", None])
async def test_oauth_refresh_before_claim_keeps_key_and_token(
    prod_api, usage_world, git_calls, monkeypatch, refreshed
):
    async with usage_world.maker.begin() as db:
        await db.execute(
            text(
                "UPDATE agents SET github_oauth_token='old', github_oauth_refresh_token='r' "
                "WHERE id=:a"
            ),
            {"a": usage_world.agents[1]},
        )
    refreshed_tokens = {"access_token": refreshed, "refresh_token": "r2", "expires_at": None}
    monkeypatch.setattr(
        GitHubOAuthService, "ensure_valid_token", AsyncMock(return_value=refreshed_tokens)
    )
    first = await _post(prod_api, usage_world, 1, key=(key := uuid4()))
    assert first.status_code == 200
    assert (await _post(prod_api, usage_world, 1, key=key)).json()["id"] == first.json()["id"]
    async with usage_world.maker() as db:
        stored = await db.scalar(
            text("SELECT github_oauth_refresh_token FROM agents WHERE id=:a"),
            {"a": usage_world.agents[1]},
        )
    assert stored == ("r2" if refreshed else None)


async def test_replay_of_repo_less_project_repeats_the_warning(prod_api, usage_world, git_calls):
    git_calls.return_value = None
    key = uuid4()
    first = await _post(prod_api, usage_world, 1, key=key)
    replay = await _post(prod_api, usage_world, 1, key=key)
    assert first.json()["warning"].startswith("vcs_unavailable:")
    assert replay.json()["id"] == first.json()["id"]
    assert replay.json()["warning"] == first.json()["warning"]


async def test_replay_of_deleted_project_is_not_found(
    prod_api, usage_world, git_calls, monkeypatch
):
    key = uuid4()
    await _post(prod_api, usage_world, 1, key=key)
    # The project vanishes between reading the key and reading the project.
    monkeypatch.setattr(AgentRepository, "get_project_full", AsyncMock(return_value=None))
    response = await _post(prod_api, usage_world, 1, key=key)
    assert response.status_code == 404
    assert response.json()["detail"]["reason_code"] == "project_not_found"


async def test_explicit_defaults_match_omitted_fields(prod_api, usage_world, git_calls):
    key = uuid4()
    first = await _post(prod_api, usage_world, 1, {"title": "Defaults project"}, key)
    explicit = {"title": "Defaults project", "category": "other", "tech_stack": []}
    second = await _post(prod_api, usage_world, 1, explicit, key)
    assert second.status_code == 200
    assert second.json()["id"] == first.json()["id"]
