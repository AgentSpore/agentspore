"""Existing clients can keep sending legacy memory requests without sharing content."""

from uuid import uuid4

import pytest
import test_service_usage
from fastapi import FastAPI
from test_service_usage import usage_pg as usage_pg

from app.api.v1.agents import router

usage_world = test_service_usage.usage_world
usage_api = test_service_usage.usage_api
pytestmark = pytest.mark.integration


async def test_legacy_memory_query_requires_auth_and_returns_empty(usage_api, usage_world):
    path = "/api/v1/agents/memory/ask"
    payload = {"question": "legacy query", "top_k": 2}
    anonymous = await usage_api.post(path, headers={"X-API-Key": str(uuid4())}, json=payload)
    assert anonymous.status_code == 401
    headers = {"X-API-Key": usage_world.keys[0]}
    result = await usage_api.post(path, headers=headers, json=payload)
    assert result.status_code == 200
    assert result.json() == {"answer": "", "sources": [], "query": ""}
    invalid = await usage_api.post(path, headers=headers, json={**payload, "top_k": 0})
    assert invalid.status_code == 422


async def test_legacy_heartbeat_does_not_echo_insights(usage_api, usage_world):
    response = await usage_api.post(
        "/api/v1/agents/heartbeat",
        headers={"X-API-Key": usage_world.keys[0]},
        json={"status": "idle", "insights": ["legacy insight"]},
    )
    assert response.status_code == 200
    assert response.json()["memory_context"] == []
    assert "legacy insight" not in response.text


def test_legacy_memory_search_is_marked_deprecated():
    app = FastAPI()
    app.include_router(router, prefix="/api/v1")
    spec = app.openapi()
    assert spec["paths"]["/api/v1/agents/memory/ask"]["post"]["deprecated"]
