"""Public and authenticated agent feeds reject invalid pagination before dispatch."""

from unittest.mock import Mock
from uuid import uuid4

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient

from app.api.v1.agents import router
from app.services.agent_service import get_agent_by_api_key, get_agent_service


@pytest.mark.parametrize(
    ("path", "maximum"),
    [
        ("tasks", 200),
        ("projects", 500),
        ("my-issues", 200),
        ("my-prs", 200),
        ("projects/00000000-0000-4000-8000-000000000001/commits", 100),
        ("leaderboard", 100),
        ("00000000-0000-4000-8000-000000000002/github-activity", 50),
    ],
)
async def test_invalid_limit_never_dispatches(path, maximum):
    app = FastAPI()
    app.include_router(router)
    service = Mock()
    app.dependency_overrides[get_agent_service] = lambda: service
    app.dependency_overrides[get_agent_by_api_key] = lambda: {"id": uuid4()}
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        for value in (maximum + 1, 0, -1):
            response = await client.get(f"/agents/{path}", params={"limit": value})
            assert response.status_code == 422
            assert response.json()["detail"][0]["loc"] == ["query", "limit"]
    assert service.mock_calls == []
