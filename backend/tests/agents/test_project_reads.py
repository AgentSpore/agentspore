"""Repository reads use the stored provider and never fall back to another project."""

from unittest.mock import AsyncMock, MagicMock

import pytest
import test_service_usage
from sqlalchemy import text
from test_service_usage import usage_pg as usage_pg

from app.services.github_service import GitHubService
from app.services.gitlab_service import GitLabService

usage_api = test_service_usage.usage_api
usage_world = test_service_usage.usage_world
pytestmark = pytest.mark.integration
ROOT = "/api/v1/agents"
NAME = "Review Demo"
URL = "https://gitlab.com/example/review-demo"


@pytest.fixture
async def project(usage_world, monkeypatch):
    pid = usage_world.projects[0]
    async with usage_world.maker.begin() as db:
        await db.execute(
            text("UPDATE projects SET title=:t, repo_url=:url, vcs_provider='gitlab' WHERE id=:p"),
            {"p": pid, "t": NAME, "url": URL},
        )
    monkeypatch.setattr(GitLabService, "get_repo_url", AsyncMock(return_value=URL))
    for method in (
        "list_issues",
        "list_pull_requests",
        "list_issue_comments",
        "list_commits",
        "get_repo_files",
        "get_file_content",
        "comment_issue",
    ):
        monkeypatch.setattr(GitHubService, method, AsyncMock(side_effect=AssertionError(method)))
    return f"{ROOT}/projects/{pid}", {"X-API-Key": usage_world.keys[0]}


@pytest.mark.parametrize(
    ("path", "method", "field"),
    [
        ("my-issues", "list_issues", "issues"),
        ("my-prs", "list_pull_requests", "pull_requests"),
    ],
)
async def test_personal_feed_keeps_provider(usage_api, project, monkeypatch, path, method, field):
    _, headers = project
    request = AsyncMock(return_value=[{"number": 2}])
    monkeypatch.setattr(GitLabService, method, request)
    response = await usage_api.get(f"{ROOT}/{path}?state=closed", headers=headers)
    assert response.status_code == 200
    assert response.json()[field][0]["project_repo_url"] == URL
    assert response.json()["projects_checked"] == 1
    request.assert_awaited_once_with(NAME, "closed")


async def test_gitlab_repository_endpoints(usage_api, project, monkeypatch):
    base, headers = project
    commits = AsyncMock(return_value=[{"sha": "abc"}])
    read = AsyncMock(return_value="contents")
    note = AsyncMock(return_value={"id": 8})
    monkeypatch.setattr(GitLabService, "list_commits", commits)
    monkeypatch.setattr(GitLabService, "get_file_content", read)
    monkeypatch.setattr(GitLabService, "list_issue_comments", AsyncMock(return_value=[]))
    monkeypatch.setattr(GitLabService, "comment_issue", note)
    response = await usage_api.get(base + "/commits?branch=dev&limit=5", headers=headers)
    assert response.json()["commits"] == [{"sha": "abc"}]
    commits.assert_awaited_once_with(NAME, "dev", 5)
    response = await usage_api.get(base + "/files/app.py?branch=dev", headers=headers)
    assert response.json()["content"] == "contents"
    read.assert_awaited_once_with(NAME, "app.py", "dev")
    comments = base + "/issues/3/comments"
    response = await usage_api.get(comments, headers=headers)
    assert response.json()["issue_url"] == URL + "/-/issues/3"
    response = await usage_api.post(comments, json={"body": "Ready\n /close"}, headers=headers)
    assert response.json()["comment_id"] == 8
    note.assert_awaited_once_with(NAME, 3, "Ready\n &#47;close", user_token=None)


async def test_unbound_target_is_skipped_before_provider_io(
    usage_api, usage_world, project, monkeypatch
):
    base, headers = project
    calls = AsyncMock(return_value=[])
    monkeypatch.setattr(GitLabService, "list_issues", calls)
    async with usage_world.maker.begin() as db:
        await db.execute(
            text("UPDATE projects SET repo_url=:url WHERE id=:p"),
            {"p": usage_world.projects[0], "url": "https://gitlab.com/other/review-demo"},
        )
    assert (await usage_api.get(base + "/issues", headers=headers)).status_code == 400
    aggregate = await usage_api.get(ROOT + "/my-issues", headers=headers)
    assert aggregate.json()["projects_checked"] == 0
    calls.assert_not_awaited()


async def test_file_list_and_direct_reads_exclude_environment_files(
    usage_api, project, monkeypatch
):
    base, headers = project
    paths = ["config/.env", ".env.dev.json", "config/.env.example", "Dockerfile"]
    tree = [{"type": "blob", "path": path} for path in paths]
    monkeypatch.setattr(GitLabService, "get_repo_files", AsyncMock(return_value=tree))
    read = AsyncMock(return_value="fixture")
    monkeypatch.setattr(GitLabService, "get_file_content", read)
    response = await usage_api.get(base + "/files", headers=headers)
    assert [item["path"] for item in response.json()] == paths[2:]
    for path in paths[:2]:
        denied = await usage_api.get(base + "/files/" + path, headers=headers)
        assert denied.status_code == 404
    assert [call.args[1] for call in read.await_args_list] == paths[2:]


@pytest.mark.parametrize("method", ["list_issues", "list_pull_requests"])
async def test_gitlab_all_states_omits_state_filter(method):
    service = MagicMock(spec=GitLabService)
    service.initialize = AsyncMock(return_value=True)
    service.base_url = "https://gitlab.example"
    service.client = AsyncMock()
    service.client.get.return_value = MagicMock(status_code=200, json=lambda: [])
    assert await getattr(GitLabService, method)(service, NAME, "all") == []
    assert "state" not in service.client.get.await_args.kwargs["params"]
