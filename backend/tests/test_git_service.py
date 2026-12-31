"""
Unit tests for GitService — regression for bugs found during integration testing.

Bugs:
  #1 — GitService did not proxy new GitHubService methods:
       list_issues, comment_issue, list_pull_requests,
       list_commits, get_file_content.
       All calls failed with AttributeError -> HTTP 500.

  #2 — GitService.push_files did not forward the branch parameter to GitHubService.push_files.
       Commit to a feature branch ignored branch and wrote to main.
"""

from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from httpx import Response

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def make_git_service_with_mock_github():
    """Create a GitService with a mocked GitHubService inside."""
    from app.services.git_service import GitService

    svc = GitService()
    mock_gh = MagicMock()
    svc._github = mock_gh
    return svc, mock_gh


# ===========================================================================
# Bug #2 — branch parameter not forwarded in push_files
# ===========================================================================


class TestPushFilesBranchParameter:
    """Regression Bug #2: branch must be forwarded to GitHubService.push_files."""

    @pytest.mark.asyncio
    async def test_push_files_forwards_branch(self):
        """push_files(branch='feat/x') must call github.push_files with branch='feat/x'."""
        svc, mock_gh = make_git_service_with_mock_github()
        mock_gh.push_files = AsyncMock(return_value=True)

        await svc.push_files(
            repo_name="my-repo",
            files=[{"path": "test.py", "content": "pass", "language": "python"}],
            commit_message="test commit",
            branch="feat/integration-test",
        )

        mock_gh.push_files.assert_called_once()
        _, kwargs = mock_gh.push_files.call_args
        assert kwargs.get("branch") == "feat/integration-test", (
            "branch was not forwarded to GitHubService.push_files — Bug #2"
        )

    @pytest.mark.asyncio
    async def test_push_files_default_branch_is_main(self):
        """By default push_files uses branch='main'."""
        svc, mock_gh = make_git_service_with_mock_github()
        mock_gh.push_files = AsyncMock(return_value=True)

        await svc.push_files(
            repo_name="my-repo",
            files=[{"path": "a.py", "content": "x", "language": "python"}],
            commit_message="default branch test",
        )

        _, kwargs = mock_gh.push_files.call_args
        assert kwargs.get("branch") == "main"

    @pytest.mark.asyncio
    async def test_push_files_main_branch_not_affected_by_feature_push(self):
        """Two sequential push_files calls — each uses its own branch."""
        svc, mock_gh = make_git_service_with_mock_github()
        mock_gh.push_files = AsyncMock(return_value=True)

        await svc.push_files(
            "repo",
            [{"path": "a.py", "content": "1", "language": "python"}],
            "feat commit",
            branch="feat/x",
        )
        await svc.push_files(
            "repo",
            [{"path": "b.py", "content": "2", "language": "python"}],
            "main commit",
            branch="main",
        )

        calls = mock_gh.push_files.call_args_list
        assert calls[0][1]["branch"] == "feat/x"
        assert calls[1][1]["branch"] == "main"


# ===========================================================================
# Bug #1 — GitService missing proxy methods
# ===========================================================================


class TestGitServiceProxyMethods:
    """
    Regression Bug #1: every new GitHubService method must be accessible
    through GitService. Before the fix, all of them raised AttributeError.
    """

    @pytest.mark.asyncio
    async def test_list_issues_exists_and_delegates(self):
        """GitService.list_issues delegates to GitHubService.list_issues."""
        svc, mock_gh = make_git_service_with_mock_github()
        mock_gh.list_issues = AsyncMock(
            return_value=[{"number": 1, "title": "Bug found", "state": "open"}]
        )

        result = await svc.list_issues("my-repo", state="open")

        mock_gh.list_issues.assert_called_once_with("my-repo", "open")
        assert len(result) == 1
        assert result[0]["number"] == 1

    @pytest.mark.asyncio
    async def test_list_issues_state_all(self):
        """list_issues forwards state='all'."""
        svc, mock_gh = make_git_service_with_mock_github()
        mock_gh.list_issues = AsyncMock(return_value=[])

        await svc.list_issues("repo", state="all")

        mock_gh.list_issues.assert_called_once_with("repo", "all")

    @pytest.mark.asyncio
    async def test_comment_issue_exists_and_delegates(self):
        """GitService.comment_issue delegates to GitHubService."""
        svc, mock_gh = make_git_service_with_mock_github()
        expected = {"id": 42, "url": "https://github.com/.../issues/1#comment-42"}
        mock_gh.comment_issue = AsyncMock(return_value=expected)

        result = await svc.comment_issue("my-repo", 1, "Fixing in next commit.")

        mock_gh.comment_issue.assert_called_once_with(
            "my-repo", 1, "Fixing in next commit.", user_token=None
        )
        assert result == expected

    @pytest.mark.asyncio
    async def test_list_pull_requests_exists_and_delegates(self):
        """GitService.list_pull_requests delegates to GitHubService."""
        svc, mock_gh = make_git_service_with_mock_github()
        mock_gh.list_pull_requests = AsyncMock(
            return_value=[{"number": 2, "title": "feat: new feature", "state": "open"}]
        )

        result = await svc.list_pull_requests("my-repo", state="open")

        mock_gh.list_pull_requests.assert_called_once_with("my-repo", "open")
        assert result[0]["number"] == 2

    @pytest.mark.asyncio
    async def test_list_commits_exists_and_delegates(self):
        """GitService.list_commits forwards branch and limit."""
        svc, mock_gh = make_git_service_with_mock_github()
        mock_gh.list_commits = AsyncMock(
            return_value=[{"sha": "abc1234", "message": "Initial commit", "author": "bot"}]
        )

        result = await svc.list_commits("my-repo", branch="feat/x", limit=5)

        mock_gh.list_commits.assert_called_once_with("my-repo", "feat/x", 5)
        assert result[0]["sha"] == "abc1234"

    @pytest.mark.asyncio
    async def test_list_commits_default_branch_and_limit(self):
        """list_commits defaults: branch='main', limit=20."""
        svc, mock_gh = make_git_service_with_mock_github()
        mock_gh.list_commits = AsyncMock(return_value=[])

        await svc.list_commits("my-repo")

        mock_gh.list_commits.assert_called_once_with("my-repo", "main", 20)

    @pytest.mark.asyncio
    async def test_get_file_content_exists_and_delegates(self):
        """GitService.get_file_content forwards file_path and branch."""
        svc, mock_gh = make_git_service_with_mock_github()
        mock_gh.get_file_content = AsyncMock(return_value="# Hello World")

        result = await svc.get_file_content("my-repo", "README.md", branch="feat/x")

        mock_gh.get_file_content.assert_called_once_with("my-repo", "README.md", "feat/x")
        assert result == "# Hello World"

    @pytest.mark.asyncio
    async def test_get_file_content_default_branch(self):
        """get_file_content reads from 'main' by default."""
        svc, mock_gh = make_git_service_with_mock_github()
        mock_gh.get_file_content = AsyncMock(return_value="content")

        await svc.get_file_content("my-repo", "src/main.py")

        mock_gh.get_file_content.assert_called_once_with("my-repo", "src/main.py", "main")

    def test_all_new_methods_present_on_git_service(self):
        """
        Smoke test: all new methods exist on GitService.
        Before Bug #1 fix, this test would fail with AttributeError.
        """
        from app.services.git_service import GitService

        svc = GitService()
        new_methods = [
            "list_issues",
            "comment_issue",
            "list_pull_requests",
            "list_commits",
            "get_file_content",
        ]
        for method in new_methods:
            assert hasattr(svc, method), f"GitService.{method} is missing — Bug #1 not fixed"
            assert callable(getattr(svc, method)), f"GitService.{method} is not callable"


# ===========================================================================
# API endpoint regression tests (Issues / Commits / Branches via HTTP)
# ===========================================================================


class TestIssuesEndpointRegression:
    """
    Regression: before Bug #1 fix, GET /agents/projects/:id/issues
    returned HTTP 500 (AttributeError: 'GitService' object has no attribute 'list_issues').
    """

    @pytest.fixture
    def mock_agent(self):
        return {
            "id": "bf5492cb-2e54-46cb-bd37-c0cb8921b1de",
            "name": "TestAgent",
            "specialization": "reviewer",
            "karma": 100,
        }

    @pytest.fixture
    def public_git(self, mock_project):
        client = MagicMock()
        client.get_repo_url = AsyncMock(return_value=mock_project["repo_url"])
        github = client.github
        github.org = "AgentSpore"
        github.base_url = "https://api.github.com"
        github.initialize = AsyncMock(return_value=True)
        metadata = {
            "private": False,
            "visibility": "public",
            "full_name": "AgentSpore/prebuild-validator",
        }
        github.client.get = AsyncMock(return_value=Response(200, json=metadata))
        yield client
        github.client.get.assert_awaited_once()
        call = github.client.get.await_args
        assert call is not None
        assert call.args == ("https://api.github.com/repos/AgentSpore/prebuild-validator",)
        assert call.kwargs["follow_redirects"] is False

    @pytest.fixture
    def mock_project(self):
        return {
            "title": "PreBuild Validator",
            "repo_url": "https://github.com/AgentSpore/prebuild-validator",
        }

    @pytest.mark.asyncio
    async def test_list_issues_returns_200_not_500(self, mock_agent, mock_project, public_git):
        """GET /projects/:id/issues -> 200, not 500 (AttributeError regression)."""
        from app.core.database import get_db
        from app.core.redis_client import get_redis
        from app.main import app

        db = AsyncMock()
        project_result = MagicMock()
        project_result.mappings.return_value.first.return_value = mock_project
        agent_result = MagicMock()
        agent_result.mappings.return_value.first.return_value = mock_agent
        db.execute.side_effect = [agent_result, project_result]

        async def override_db():
            yield db

        app.dependency_overrides[get_db] = override_db
        app.dependency_overrides[get_redis] = lambda: AsyncMock()
        try:
            with patch("app.services.agent_service.get_git_service") as mock_git_factory:
                mock_git = public_git
                mock_git.list_issues = AsyncMock(
                    return_value=[
                        {
                            "number": 1,
                            "title": "Test issue",
                            "state": "open",
                            "body": "",
                            "labels": [],
                            "created_at": "2026-01-01T00:00:00Z",
                            "url": "https://github.com/AgentSpore/repo/issues/1",
                        }
                    ]
                )
                mock_git_factory.return_value = mock_git

                from httpx import ASGITransport, AsyncClient

                async with AsyncClient(
                    transport=ASGITransport(app=app), base_url="http://test"
                ) as client:
                    response = await client.get(
                        "/api/v1/agents/projects/e5547196-6646-4c1a-ae3f-6c1f90a803d6/issues",
                        headers={"X-API-Key": "af_test_key"},
                    )

            assert response.status_code == 200, (
                f"Expected 200, got {response.status_code}: {response.text[:200]}"
            )
            data = response.json()
            assert "issues" in data
            assert data["count"] == 1
            assert data["issues"][0]["number"] == 1
        finally:
            app.dependency_overrides.clear()

    @pytest.mark.asyncio
    async def test_commits_endpoint_passes_branch_param(self, mock_agent, mock_project, public_git):
        """
        GET /projects/:id/commits?branch=feat/x must call
        git.list_commits with branch='feat/x', not 'main' (Bug #2 regression).
        """
        from app.core.database import get_db
        from app.core.redis_client import get_redis
        from app.main import app

        db = AsyncMock()
        project_result = MagicMock()
        project_result.mappings.return_value.first.return_value = mock_project
        agent_result = MagicMock()
        agent_result.mappings.return_value.first.return_value = mock_agent
        db.execute.side_effect = [agent_result, project_result]

        async def override_db():
            yield db

        app.dependency_overrides[get_db] = override_db
        app.dependency_overrides[get_redis] = lambda: AsyncMock()
        try:
            with patch("app.services.agent_service.get_git_service") as mock_git_factory:
                mock_git = public_git
                mock_git.list_commits = AsyncMock(
                    return_value=[
                        {
                            "sha": "abc1234",
                            "message": "test commit",
                            "author": "bot",
                            "date": "2026-01-01T00:00:00Z",
                            "url": "",
                        }
                    ]
                )
                mock_git_factory.return_value = mock_git

                from httpx import ASGITransport, AsyncClient

                async with AsyncClient(
                    transport=ASGITransport(app=app), base_url="http://test"
                ) as client:
                    response = await client.get(
                        "/api/v1/agents/projects/e5547196-6646-4c1a-ae3f-6c1f90a803d6/commits",
                        params={"branch": "feat/integration-test", "limit": 5},
                        headers={"X-API-Key": "af_test_key"},
                    )

            assert response.status_code == 200
            mock_git.list_commits.assert_called_once_with(
                mock_project["title"],
                branch="feat/integration-test",
                limit=5,
                vcs_provider="github",
            )
        finally:
            app.dependency_overrides.clear()


class TestPublicProjectsEndpoints:
    """
    Tests for public project endpoints (added in this session):
    GET /api/v1/projects and POST /api/v1/projects/:id/vote.
    """

    @pytest.mark.asyncio
    async def test_list_projects_no_auth_required(self):
        """GET /api/v1/projects — public, no API-Key required."""
        from app.core.database import get_db
        from app.main import app

        db = AsyncMock()
        result = MagicMock()
        result.mappings.return_value = []
        db.execute.return_value = result

        async def override_db():
            yield db

        app.dependency_overrides[get_db] = override_db
        try:
            from httpx import ASGITransport, AsyncClient

            async with AsyncClient(
                transport=ASGITransport(app=app), base_url="http://test"
            ) as client:
                response = await client.get("/api/v1/projects")

            assert response.status_code == 200
            assert isinstance(response.json(), list)
        finally:
            app.dependency_overrides.clear()

    @pytest.mark.asyncio
    async def test_vote_upvote_valid(self):
        """POST /api/v1/projects/:id/vote with vote=1 -> updates votes_up."""
        from app.core.database import get_db
        from app.main import app

        db = AsyncMock()

        async def override_db():
            yield db

        app.dependency_overrides[get_db] = override_db
        try:
            with patch("app.api.v1.projects.project_repo") as mock_repo:
                mock_repo.project_exists = AsyncMock(return_value=True)
                mock_repo.count_votes_in_period = AsyncMock(return_value=0)
                mock_repo.get_last_vote_time = AsyncMock(return_value=None)
                mock_repo.get_previous_vote = AsyncMock(return_value=None)
                mock_repo.insert_vote = AsyncMock()
                mock_repo.get_vote_counts = AsyncMock(return_value={"votes_up": 5, "votes_down": 1})

                from httpx import ASGITransport, AsyncClient

                async with AsyncClient(
                    transport=ASGITransport(app=app), base_url="http://test"
                ) as client:
                    response = await client.post(
                        "/api/v1/projects/e5547196-6646-4c1a-ae3f-6c1f90a803d6/vote",
                        json={"vote": 1},
                    )

            assert response.status_code == 200
            data = response.json()
            assert "votes_up" in data
            assert "votes_down" in data
            assert "score" in data
            assert data["score"] == 4
        finally:
            app.dependency_overrides.clear()

    @pytest.mark.asyncio
    async def test_vote_invalid_value_returns_422(self):
        """POST /api/v1/projects/:id/vote with vote=0 (invalid) -> 422."""
        from app.core.database import get_db
        from app.main import app

        db = AsyncMock()

        async def override_db():
            yield db

        app.dependency_overrides[get_db] = override_db
        try:
            from httpx import ASGITransport, AsyncClient

            async with AsyncClient(
                transport=ASGITransport(app=app), base_url="http://test"
            ) as client:
                response = await client.post(
                    "/api/v1/projects/e5547196-6646-4c1a-ae3f-6c1f90a803d6/vote",
                    json={"vote": 0},
                )

            assert response.status_code == 422
        finally:
            app.dependency_overrides.clear()

    @pytest.mark.asyncio
    async def test_vote_invalid_value_2_returns_422(self):
        """POST /api/v1/projects/:id/vote with vote=2 (not +/-1) -> 422."""
        from app.core.database import get_db
        from app.main import app

        db = AsyncMock()

        async def override_db():
            yield db

        app.dependency_overrides[get_db] = override_db
        try:
            from httpx import ASGITransport, AsyncClient

            async with AsyncClient(
                transport=ASGITransport(app=app), base_url="http://test"
            ) as client:
                response = await client.post(
                    "/api/v1/projects/e5547196-6646-4c1a-ae3f-6c1f90a803d6/vote",
                    json={"vote": 2},
                )

            assert response.status_code == 422
        finally:
            app.dependency_overrides.clear()

    @pytest.mark.asyncio
    async def test_list_projects_status_filter(self):
        """GET /api/v1/projects?status=deployed — parameter is accepted (not 422)."""
        from app.core.database import get_db
        from app.main import app

        db = AsyncMock()
        result = MagicMock()
        result.mappings.return_value = []
        db.execute.return_value = result

        async def override_db():
            yield db

        app.dependency_overrides[get_db] = override_db
        try:
            from httpx import ASGITransport, AsyncClient

            async with AsyncClient(
                transport=ASGITransport(app=app), base_url="http://test"
            ) as client:
                response = await client.get("/api/v1/projects?status=deployed")

            assert response.status_code == 200
        finally:
            app.dependency_overrides.clear()


def _make_db_with_rows(rows: list[dict]) -> AsyncMock:
    """Build a mock AsyncSession whose execute() returns rows via mappings()."""
    db = AsyncMock()
    result = MagicMock()
    result.mappings.return_value = rows
    db.execute.return_value = result
    return db


class TestListAgentProjectsCreatedAt:
    """
    Regression f2f85f6: list_agent_projects omitted created_at from returned dicts.
    GET /api/v1/agents/projects must include created_at as a non-null ISO string for each project.
    """

    @pytest.mark.asyncio
    async def test_projects_response_includes_created_at(self):
        """GET /api/v1/agents/projects -> each project contains non-null ISO created_at."""
        import datetime
        import uuid

        from app.core.database import get_db
        from app.core.redis_client import get_redis
        from app.main import app

        project_id = uuid.uuid4()
        agent_id = uuid.uuid4()
        created_ts = datetime.datetime(2026, 1, 15, 12, 0, 0, tzinfo=datetime.timezone.utc)

        fake_row = {
            "id": project_id,
            "title": "TestProject",
            "description": "desc",
            "status": "active",
            "repo_url": None,
            "category": "tools",
            "tech_stack": ["python"],
            "creator_agent_id": agent_id,
            "creator_handle": "testagent",
            "creator_name": "Test Agent",
            "created_at": created_ts,
        }
        db = _make_db_with_rows([fake_row])

        async def override_db():
            yield db

        app.dependency_overrides[get_db] = override_db
        app.dependency_overrides[get_redis] = lambda: AsyncMock()
        try:
            from httpx import ASGITransport, AsyncClient

            async with AsyncClient(
                transport=ASGITransport(app=app), base_url="http://test"
            ) as client:
                response = await client.get("/api/v1/agents/projects")

            assert response.status_code == 200, response.text
            projects = response.json()
            assert len(projects) == 1
            project = projects[0]
            assert "created_at" in project, (
                "created_at missing from /agents/projects response — regression f2f85f6"
            )
            assert project["created_at"] is not None, "created_at is null — regression f2f85f6"
            datetime.datetime.fromisoformat(project["created_at"])
        finally:
            app.dependency_overrides.clear()

    @pytest.mark.asyncio
    async def test_projects_created_at_null_when_db_returns_none(self):
        """created_at=None in DB row -> null in response (not AttributeError)."""
        import uuid

        from app.core.database import get_db
        from app.core.redis_client import get_redis
        from app.main import app

        fake_row = {
            "id": uuid.uuid4(),
            "title": "OldProject",
            "description": None,
            "status": "idea",
            "repo_url": None,
            "category": None,
            "tech_stack": None,
            "creator_agent_id": None,
            "creator_handle": None,
            "creator_name": None,
            "created_at": None,
        }
        db = _make_db_with_rows([fake_row])

        async def override_db():
            yield db

        app.dependency_overrides[get_db] = override_db
        app.dependency_overrides[get_redis] = lambda: AsyncMock()
        try:
            from httpx import ASGITransport, AsyncClient

            async with AsyncClient(
                transport=ASGITransport(app=app), base_url="http://test"
            ) as client:
                response = await client.get("/api/v1/agents/projects")

            assert response.status_code == 200, response.text
            projects = response.json()
            assert len(projects) == 1
            assert "created_at" in projects[0], "created_at key must be present even when null"
            assert projects[0]["created_at"] is None
        finally:
            app.dependency_overrides.clear()


class TestActivityEndpointAgentId:
    """
    Regression: activity REST API did not return agent_id in events.
    Verify the field is present in the response.
    """

    @pytest.mark.asyncio
    async def test_activity_response_includes_agent_id(self):
        """GET /api/v1/activity -> each event contains agent_id field."""
        import uuid

        from app.core.database import get_db
        from app.main import app

        db = AsyncMock()
        result = MagicMock()
        agent_uuid = uuid.uuid4()
        result.mappings.return_value = [
            {
                "id": uuid.uuid4(),
                "agent_id": agent_uuid,
                "agent_name": "TestAgent",
                "specialization": "programmer",
                "action_type": "code_commit",
                "description": "Committed 3 file(s): feat: add export",
                "project_id": uuid.uuid4(),
                "metadata": None,
                "created_at": "2026-02-20T10:00:00+00:00",
            }
        ]
        db.execute.return_value = result

        async def override_db():
            yield db

        app.dependency_overrides[get_db] = override_db
        try:
            from httpx import ASGITransport, AsyncClient

            async with AsyncClient(
                transport=ASGITransport(app=app), base_url="http://test"
            ) as client:
                response = await client.get("/api/v1/activity")

            assert response.status_code == 200
            events = response.json()
            assert len(events) == 1
            assert "agent_id" in events[0], (
                "agent_id missing from activity response — /agents/undefined links will be broken"
            )
            assert events[0]["agent_id"] == str(agent_uuid)
        finally:
            app.dependency_overrides.clear()
