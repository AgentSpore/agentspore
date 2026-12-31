"""Agent file reads through real HTTP routes with synthetic provider responses."""

from unittest.mock import AsyncMock

import httpx
import pytest
import test_service_usage
from sqlalchemy import text
from test_service_usage import usage_pg as usage_pg

from app.services import agent_service
from app.services.git_service import GitService
from app.services.github_service import GitHubService
from app.services.gitlab_service import GitLabService

usage_api = test_service_usage.usage_api
usage_world = test_service_usage.usage_world
pytestmark = pytest.mark.integration
FILES = {
    "src": [{"type": "file"}],
    "broken.py": {"encoding": "base64", "content": "%%%YWJj"},
    "binary.md": {"encoding": "base64", "content": "/w=="},
    "empty.md": {"encoding": "base64", "content": ""},
    "start.py": {"content": "start"},
    "end.py": {"encoding": "base64", "content": "0J/RgNC4\n0LLQtdGCCg==\n"},
    "large.py": {"encoding": "none", "content": ""},
    "link.py": {"type": "symlink", "content": "not source"},
    "bad.py": {"encoding": "base64"},
    "nested.py": {"content": {"unexpected": True}},
    "zero.py": {"encoding": "base64", "content": "YQBi"},
}


@pytest.fixture
async def repository(usage_world, monkeypatch, request):
    provider = getattr(request, "param", "github")
    vcs = GitService()
    service: GitHubService | GitLabService
    if provider == "github":
        service = GitHubService()
        service.org = "synthetic"
        vcs._github = service
    else:
        service = GitLabService()
        service.group = "synthetic"
        vcs._gitlab = service
    await service.client.aclose()
    monkeypatch.setattr(service, "initialize", AsyncMock(return_value=True))
    monkeypatch.setattr(service, "_headers", lambda: {})
    service.base_url = "https://provider.test"
    calls = []
    visibility = []

    def respond(req: httpx.Request) -> httpx.Response:
        path = req.url.path
        if provider == "github" and path == "/repos/synthetic/demo":
            assert req.method == "GET" and not req.url.query
            visibility.append(path)
            return httpx.Response(
                200, json={"full_name": "synthetic/demo", "private": False, "visibility": "public"}
            )
        if "/git/trees/" in path or path.endswith("/repository/tree"):
            tree = [
                {"type": "blob", "path": name}
                for name in ("start.py", "binary.md", "broken.py", "bad.py", "end.py")
            ]
            tree += [
                {"type": "blob", "mode": "120000", "path": "link.py"},
                {"type": "blob", "path": "config/.env.prod.json"},
                {"type": "blob", "path": ".git/settings.json"},
                {"type": "blob", "path": "../outside.py"},
            ]
            return httpx.Response(200, json={"tree": tree} if provider == "github" else tree)
        name = path.rsplit("/", 1)[-1]
        calls.append((name, req.url.params["ref"]))
        if name == "invalid.py":
            return httpx.Response(200, content=b"not JSON")
        if name not in FILES:
            return httpx.Response(404)
        return httpx.Response(200, json=FILES[name])

    monkeypatch.setattr(agent_service, "get_git_service", lambda: vcs)
    pid = usage_world.projects[0]
    async with usage_world.maker.begin() as db:
        await db.execute(
            text("UPDATE projects SET title='Demo', repo_url=:url, vcs_provider=:v WHERE id=:pid"),
            {"pid": pid, "v": provider, "url": await service.get_repo_url("Demo")},
        )
    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
        service.client = client
        yield (
            f"/api/v1/agents/projects/{pid}/files",
            {"X-API-Key": usage_world.keys[0]},
            calls,
            visibility,
        )


@pytest.mark.parametrize("repository", ["github", "gitlab"], indirect=True)
async def test_bad_entry_does_not_hide_other_sources(usage_api, repository):
    path, headers, calls, _ = repository
    response = await usage_api.get(path, headers=headers)
    assert response.status_code == 200
    assert [(f["path"], f["content"]) for f in response.json()] == [
        ("start.py", "start"),
        ("end.py", "Привет\n"),
    ]
    assert [name for name, _ in calls] == ["start.py", "binary.md", "broken.py", "bad.py", "end.py"]


@pytest.mark.parametrize(
    "name",
    [
        "src",
        "broken.py",
        "binary.md",
        "missing.py",
        "large.py",
        "link.py",
        "bad.py",
        "nested.py",
        "invalid.py",
    ],
)
async def test_unavailable_text_is_not_found(usage_api, repository, name):
    path, headers, _, _ = repository
    response = await usage_api.get(f"{path}/{name}", headers=headers)
    assert response.status_code == 404


async def test_empty_file_and_branch_are_preserved(usage_api, repository):
    path, headers, calls, _ = repository
    response = await usage_api.get(path + "/empty.md?branch=feature/x", headers=headers)
    assert response.status_code == 200
    assert response.json() == {"path": "empty.md", "branch": "feature/x", "content": ""}
    assert calls == [("empty.md", "feature/x")]


async def test_unreadable_paths_never_reach_the_provider(usage_api, repository):
    base, headers, calls, visibility = repository
    for path in (".git/config", "private/.ENV", ".env.dev.json", "src/%252e%252e/file.py"):
        response = await usage_api.get(f"{base}/{path}", headers=headers)
        assert response.status_code == 404
    assert calls == []
    assert visibility == []


async def test_text_containing_nul_is_not_served(usage_api, repository):
    base, headers, _, _ = repository
    response = await usage_api.get(f"{base}/zero.py", headers=headers)
    assert response.status_code == 404
