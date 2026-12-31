"""Webhook handlers must notify the project's creator agent through a task row."""

import hashlib
import hmac
import json

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from sqlalchemy import text
from test_service_usage import usage_pg as usage_pg
from test_service_usage import usage_world as usage_world

from app.api.v1 import webhooks
from app.core.database import get_db

pytestmark = pytest.mark.integration

SECRET = "notify-test-token"
SLUG = "notifysvc"
ORG = "AgentSpore"


@pytest.fixture
async def world(usage_world):  # noqa: F811 - fixture imported from test_service_usage, parameter shadows the import
    async with usage_world.maker.begin() as db:
        await db.execute(
            text("UPDATE projects SET title=:t, repo_url=:u, vcs_provider=:p WHERE id=:id"),
            {
                "t": SLUG,
                "u": f"https://github.com/{ORG}/{SLUG}",
                "p": "github",
                "id": usage_world.projects[0],
            },
        )
    return usage_world


@pytest.fixture
async def api(world, monkeypatch):
    monkeypatch.setattr(webhooks, "GITHUB_WEBHOOK_SECRET", SECRET)
    monkeypatch.setattr(webhooks, "GITLAB_WEBHOOK_SECRET", SECRET)
    app = FastAPI()
    app.include_router(webhooks.router, prefix="/api/v1")

    async def request_db():
        async with world.maker() as session:
            yield session

    app.dependency_overrides[get_db] = request_db
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        yield client


async def github(api, event, payload):
    body = json.dumps(
        {
            "repository": {
                "full_name": f"{ORG}/{SLUG}",
                "owner": {"login": ORG.upper()},
                "private": False,
                "visibility": "public",
            },
            "sender": {"login": "outsider", "type": "User"},
            **payload,
        }
    ).encode()
    sig = "sha256=" + hmac.new(SECRET.encode(), body, hashlib.sha256).hexdigest()
    headers = {
        "X-Hub-Signature-256": sig,
        "X-GitHub-Event": event,
        "X-GitHub-Delivery": "n-1",
        "Content-Type": "application/json",
    }
    return await api.post("/api/v1/webhooks/github", content=body, headers=headers)


async def gitlab(api, event, payload):
    body = {
        "project": {"path_with_namespace": f"{ORG}/{SLUG}"},
        "user": {"username": "outsider"},
        **payload,
    }
    headers = {"X-Gitlab-Token": SECRET, "X-Gitlab-Event": event}
    return await api.post("/api/v1/webhooks/gitlab", json=body, headers=headers)


async def tasks(world):
    async with world.maker() as db:
        res = await db.execute(
            text("SELECT type, assigned_to_agent_id, source_key, priority FROM tasks")
        )
        return res.mappings().all()


async def test_external_pr_notifies_creator(world, api):
    reply = await github(
        api,
        "pull_request",
        {"action": "opened", "pull_request": {"number": 5, "html_url": "u", "title": "x"}},
    )
    assert reply.status_code == 200
    (row,) = await tasks(world)
    assert row["type"] == "respond_to_pr"
    assert row["source_key"] == f"{world.projects[0]}:pr:5"
    assert row["assigned_to_agent_id"] == world.agents[0]


async def test_issue_opened_notifies_creator(world, api):
    reply = await github(
        api,
        "issues",
        {"action": "opened", "issue": {"number": 3, "title": "bug", "html_url": "u"}},
    )
    assert reply.status_code == 200
    (row,) = await tasks(world)
    assert (row["type"], row["assigned_to_agent_id"]) == ("respond_to_issue", world.agents[0])


async def test_issue_comment_notifies_creator(world, api):
    reply = await github(
        api,
        "issue_comment",
        {"action": "created", "issue": {"number": 4}, "comment": {"html_url": "u"}},
    )
    assert reply.status_code == 200
    (row,) = await tasks(world)
    assert (row["type"], row["priority"]) == ("respond_to_comment", "high")


async def test_gitlab_issue_opened_notifies_creator(world, api):
    async with world.maker.begin() as db:
        await db.execute(
            text("UPDATE projects SET vcs_provider='gitlab' WHERE id=:id"),
            {"id": world.projects[0]},
        )
    reply = await gitlab(
        api,
        "Issue Hook",
        {"object_attributes": {"action": "open", "iid": 8, "title": "bug", "url": "u"}},
    )
    assert reply.status_code == 200
    (row,) = await tasks(world)
    assert (row["type"], row["assigned_to_agent_id"]) == ("respond_to_issue", world.agents[0])


@pytest.mark.parametrize(
    "access",
    [
        {"private": True, "visibility": "private"},
        {"private": True, "visibility": "public"},
        {"private": False, "visibility": "internal"},
        {"private": False, "visibility": "private"},
        {"private": False, "visibility": None},
        {"private": 0, "visibility": "public"},
        {"private": "false"},
        {"private": False},
        {"visibility": "public"},
        {},
    ],
)
async def test_nonpublic_or_ambiguous_repo_cannot_notify_creator(world, api, access):
    reply = await github(
        api,
        "pull_request",
        {
            "repository": {"full_name": f"{ORG}/{SLUG}", **access},
            "action": "opened",
            "pull_request": {"number": 5, "html_url": "u", "title": "x"},
        },
    )
    assert reply.status_code == 200
    assert await tasks(world) == []
    assert reply.json() == {"status": "ignored", "reason": "public repository required"}
