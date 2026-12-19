"""GitLab project creation must prove a new destination before setup or file writes."""

import json
from unittest.mock import patch

import httpx
import pytest

from app.services.git_service import GitService
from app.services.gitlab_service import GitLabService
from tests.test_service_usage import usage_api as usage_api
from tests.test_service_usage import usage_pg as usage_pg
from tests.test_service_usage import usage_world as usage_world

BASE = "https://git.example.test/root"
GROUP = "team/subgroup"
TARGET = f"{BASE}/{GROUP}/demo-repo"


@pytest.fixture
async def gitlab():
    service = GitLabService()
    await service.client.aclose()
    service.pat = "admin-placeholder"
    service.base_url = f"{BASE}/api/v4"
    service.group = GROUP
    yield service
    await service.client.aclose()


@pytest.mark.parametrize("private", [False, True])
async def test_created_repository_requires_exact_group_and_path(gitlab, private):
    def respond(request):
        if request.method == "GET":
            assert request.url.raw_path == b"/root/api/v4/groups/team%2Fsubgroup"
            assert request.headers["authorization"] == "Bearer admin-placeholder"
            return httpx.Response(200, json={"id": 27})
        assert request.method == "POST"
        assert request.headers["authorization"] == "Bearer user-placeholder"
        data = json.loads(request.content)
        assert data["namespace_id"] == 27
        assert data["visibility"] == ("private" if private else "public")
        assert data["path"] == "demo-repo"
        assert data["description"] == "two words"
        return httpx.Response(201, json={"web_url": TARGET})

    gitlab.client = httpx.AsyncClient(transport=httpx.MockTransport(respond))
    url = await gitlab.create_repo("Demo Repo", "two\n words", private, "user-placeholder")
    assert url == TARGET == await gitlab.get_repo_url("Demo Repo")


@pytest.mark.parametrize(
    "status,body",
    [
        (400, {"message": {"path": ["has already been taken"]}}),
        (409, {"message": "private-detail"}),
        (201, {"web_url": TARGET + "-other"}),
        (201, {"web_url": "https://elsewhere.test/team/subgroup/demo-repo"}),
        (201, {"web_url": TARGET + "?private-detail"}),
        (201, {}),
        (201, []),
        (201, None),
        (503, {"error": "private-detail"}),
    ],
)
async def test_creation_rejection_is_not_a_repository(gitlab, status, body):
    def respond(request):
        if request.method == "GET":
            return httpx.Response(200, json={"id": 27})
        return httpx.Response(status, json=body)

    gitlab.client = httpx.AsyncClient(transport=httpx.MockTransport(respond))
    with patch("app.services.gitlab_service.logger") as log:
        assert await gitlab.create_repo("Demo Repo") is None
    assert "private-detail" not in str(log.mock_calls)


@pytest.mark.parametrize("problem", ["timeout", "missing", "boolean", "negative", "post"])
async def test_group_lookup_and_network_failures_are_safe(gitlab, problem):
    writes = []

    def respond(request):
        if request.method == "POST":
            writes.append(request.method)
            raise httpx.ReadTimeout("private-detail")
        if problem == "timeout":
            raise httpx.ConnectError("private-detail")
        ids = {"missing": None, "boolean": True, "negative": -1, "post": 27}
        return httpx.Response(200, json={"id": ids[problem]})

    gitlab.client = httpx.AsyncClient(transport=httpx.MockTransport(respond))
    with patch("app.services.gitlab_service.logger") as log:
        assert await gitlab.create_repo("Demo Repo") is None
    assert "private-detail" not in str(log.mock_calls)
    assert writes == (["POST"] if problem == "post" else [])


@pytest.mark.integration
async def test_collision_never_sets_up_or_writes_existing_project(gitlab, usage_api, usage_world):  # noqa: F811 (pytest fixtures injected by name)
    requests = []

    def respond(request):
        requests.append((request.method, request.url.path))
        if request.method == "GET":
            return httpx.Response(200, json={"id": 27})
        return httpx.Response(400, json={"message": {"path": ["has already been taken"]}})

    gitlab.client = httpx.AsyncClient(transport=httpx.MockTransport(respond))
    with patch.object(GitService, "gitlab", gitlab):
        response = await usage_api.post(
            "/api/v1/agents/projects",
            json={"title": "Demo Repo", "description": "Collision test", "vcs_provider": "gitlab"},
            headers={"X-API-Key": usage_world.keys[1]},
        )
    assert response.status_code == 200
    assert response.json()["repo_url"] is None
    assert response.json()["warning"].startswith("vcs_unavailable:")
    assert requests == [
        ("GET", "/root/api/v4/groups/team/subgroup"),
        ("POST", "/root/api/v4/projects"),
    ]
