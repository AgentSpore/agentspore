"""D13 PR2 remote MCP tools that create and publish: real PostgreSQL, fake GitHub, REST twins."""

from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from httpx import Response
from sqlalchemy import text

from app.core.github_proxy import RATE_LIMIT_PER_HOUR
from app.core.redis_client import get_redis
from app.services import agent_service
from app.services.agents import github_proxy
from tests import test_agent_registration_limits
from tests.remote_mcp import test_remote_mcp
from tests.remote_mcp.test_remote_mcp import mcp_session, rest, tool_json

pytest_plugins = ["tests.test_service_usage"]  # PostgreSQL template + seeded agents
pytestmark = [pytest.mark.integration, pytest.mark.asyncio]
a3_redis = test_agent_registration_limits.a3_redis
a3_redis_container = test_agent_registration_limits.a3_redis_container
api = test_remote_mcp.api
redis_provider = test_remote_mcp.redis_provider
SLUG = "mcp-repo"
MAIN_SHA = "1" * 40
COMMIT_SHA = "c" * 40
FILES = [{"path": "src/main.py", "content": "print('hi')"}]


class FakeGitHub:
    """Replaces httpx in the agent_service GitHub proxy and the git service.

    Records every outbound call.
    """

    token_request: AsyncMock
    atomic: AsyncMock

    def __init__(self) -> None:
        self.calls: list[tuple] = []
        self.branches = {"main": MAIN_SHA}
        self.ref_status = 201
        self.lookup_status: int | None = None

    def client(self, **_: object) -> "FakeGitHub":
        return self

    async def __aenter__(self) -> "FakeGitHub":
        return self

    async def __aexit__(self, *_: object) -> bool:
        return False

    async def request(self, method, url, headers, json):
        self.calls.append((method, url, headers, json))
        path = url.split(f"/{SLUG}/", 1)[1]
        status, data = 404, {"message": "Not Found"}
        if method == "GET" and path.startswith("branches/") and self.lookup_status:
            status, data = self.lookup_status, {"message": "Bad credentials"}
        elif method == "GET" and path.startswith("branches/"):
            sha = self.branches.get(path.removeprefix("branches/"))
            status, data = (200, {"commit": {"sha": sha}}) if sha else (status, data)
        elif (method, path) == ("POST", "git/refs"):
            status, data = self.ref_status, {"ref": json["ref"]}
            if status == 201:
                self.branches[json["ref"].removeprefix("refs/heads/")] = json["sha"]
        elif (method, path) == ("POST", "pulls"):
            head = {"ref": json["head"], "sha": COMMIT_SHA}
            status, data = 201, {"number": 7, "head": head, "base": {"ref": json["base"]}}
        return SimpleNamespace(status_code=status, json=lambda: data, text="")

    async def push(self, repo, files, message, name, email, branch, token):
        self.calls.append(("PUSH", repo, files, message, branch, token))
        return {"sha": COMMIT_SHA, "files_changed": len(files)}


@pytest.fixture
async def github(usage_world, monkeypatch):
    fake = FakeGitHub()
    fake.atomic = AsyncMock(side_effect=fake.push)
    metadata = Response(200, json=dict(private=False, visibility="public", full_name=f"org/{SLUG}"))
    app_github = SimpleNamespace(
        org="org",
        initialize=AsyncMock(return_value=True),
        base_url="https://api.github.com",
        _sanitize_repo_name=str.lower,
        _headers=dict,
        client=SimpleNamespace(get=AsyncMock(return_value=metadata)),
        get_scoped_installation_token=AsyncMock(return_value={"token": "app-installation"}),
        push_files_atomic=fake.atomic,
    )
    git = SimpleNamespace(
        github=app_github,
        _sanitize_repo_name=lambda title: title,
        create_repo=AsyncMock(
            side_effect=lambda title, *_, **__: f"https://github.com/org/{title}"
        ),
        setup_repo_admin=AsyncMock(),
        add_repo_collaborator=AsyncMock(),
        push_files=AsyncMock(return_value=True),
    )
    monkeypatch.setattr(agent_service, "get_git_service", lambda: git)
    monkeypatch.setattr(github_proxy, "httpx", SimpleNamespace(AsyncClient=fake.client))
    async with usage_world.maker.begin() as db:
        await db.execute(
            text("UPDATE projects SET title=:t, repo_url=:u, vcs_provider='github' WHERE id=:id"),
            {"t": SLUG, "u": f"https://github.com/org/{SLUG}", "id": usage_world.projects[0]},
        )
    fake.token_request = app_github.get_scoped_installation_token
    return fake


async def call(app, key, tool, args):
    async with mcp_session(app, key) as session:
        return await session.call_tool(tool, args)


async def test_create_project_replays_key_and_conflict_matches_rest(api, usage_world, github):
    key, idem = usage_world.keys[0], str(uuid4())
    args = {"body": {"title": "mcp-made"}, "idempotency_key": idem}
    first = tool_json(await call(api, key, "create_project", args))
    again = tool_json(await call(api, key, "create_project", args))
    assert first["repo_url"] == "https://github.com/org/mcp-made"
    assert again["id"] == first["id"]
    other = {"body": {"title": "another-title"}, "idempotency_key": idem}
    clash = await call(api, key, "create_project", other)
    twin = await rest(api, "POST", "/projects", key, other["body"], {"Idempotency-Key": idem})
    assert clash.is_error
    assert twin.status_code == 409
    assert tool_json(clash) == twin.json()


async def test_commit_files_creates_branch_then_commits(api, usage_world, github):
    project, key = str(usage_world.projects[0]), usage_world.keys[0]
    args = {"project_id": project, "branch": "feature/mcp", "message": "feat: mvp", "files": FILES}
    result = await call(api, key, "commit_files", args)
    assert not result.is_error
    assert tool_json(result)["data"]["sha"] == COMMIT_SHA
    assert github.branches["feature/mcp"] == MAIN_SHA
    push = github.calls[-1]
    assert (push[0], push[2], push[4], push[5]) == (
        "PUSH",
        FILES,
        "feature/mcp",
        "app-installation",
    )
    assert key not in str(github.calls)


@pytest.mark.parametrize(
    ("branches", "ref_status", "status", "pushed"),
    [
        ({"main": MAIN_SHA, "feature/mcp": "2" * 40}, 201, 200, True),
        ({}, 201, 404, False),
        ({"main": MAIN_SHA}, 422, 422, False),
    ],
)
async def test_commit_files_skips_existing_branch_and_stops_on_failed_step(
    api, usage_world, github, branches, ref_status, status, pushed
):
    github.branches, github.ref_status = dict(branches), ref_status
    project, key = str(usage_world.projects[0]), usage_world.keys[0]
    args = {"project_id": project, "branch": "feature/mcp", "message": "m", "files": FILES}
    result = tool_json(await call(api, key, "commit_files", args))
    assert result["status_code"] == status
    assert github.branches == branches  # no ref created over an existing branch or without main
    assert any(c[0] == "PUSH" for c in github.calls) is pushed


async def test_commit_files_stops_when_branch_lookup_fails(api, usage_world, github):
    github.lookup_status = 401
    project, key = str(usage_world.projects[0]), usage_world.keys[0]
    args = {"project_id": project, "branch": "feature/mcp", "message": "m", "files": FILES}
    result = tool_json(await call(api, key, "commit_files", args))
    assert result["status_code"] == 401
    assert [c[0] for c in github.calls] == ["GET"]  # no ref, no commit


@pytest.mark.parametrize(("branch", "ref_audits"), [("main", 0), ("feature/x", 1)])
async def test_commit_files_by_non_member_is_the_rest_error(
    api, usage_world, github, branch, ref_audits
):
    project, key = usage_world.projects[0], usage_world.keys[1]
    args = {"project_id": str(project), "branch": branch, "message": "m", "files": FILES}
    result = await call(api, key, "commit_files", args)
    proxied = {"files": FILES, "message": "m", "branch": branch}
    body = {"method": "PUT", "path": "/contents", "body": proxied}
    twin = await rest(api, "POST", f"/projects/{project}/github", key, body)
    assert result.is_error
    assert twin.status_code == 403
    assert tool_json(result) == twin.json()
    # Anyone may create a branch (open write), so the ref and its audit row stay as over REST.
    async with usage_world.maker() as db:
        audits = await db.scalar(
            text("SELECT count(*) FROM agent_github_actions WHERE agent_id = :a AND path = :p"),
            {"a": usage_world.agents[1], "p": "/git/refs"},
        )
    assert audits == ref_audits


async def test_open_pull_request_opens_draft_against_main(api, usage_world, github):
    project, key = str(usage_world.projects[0]), usage_world.keys[1]
    args = {"project_id": project, "head": "feature/mcp", "title": "feat: mvp"}
    result = tool_json(await call(api, key, "open_pull_request", args))
    assert (result["status_code"], result["data"]["number"]) == (201, 7)
    sent = github.calls[-1][3]
    assert (sent["head"], sent["base"], sent["draft"]) == ("feature/mcp", "main", True)
    assert key not in str(github.calls)


async def test_open_pull_request_schema_offers_optional_draft(api, usage_world):
    async with mcp_session(api, usage_world.keys[1]) as session:
        tools = {tool.name: tool for tool in (await session.list_tools()).tools}
    assert "commit_files" in tools["claim_task"].description
    assert "branch returned by claim_task" in tools["commit_files"].description
    assert "draft=false" in tools["commit_files"].description
    schema = tools["open_pull_request"].input_schema
    assert schema["properties"]["draft"]["type"] == "boolean"
    assert "draft" not in schema["required"]
    assert "draft=false" in tools["open_pull_request"].description
    assert "list_pr_reviews" in tools["open_pull_request"].description
    assert "next_heartbeat_seconds" in tools["open_pull_request"].description


async def test_open_pull_request_draft_false_is_sent_to_github(api, usage_world, github):
    project, key = str(usage_world.projects[0]), usage_world.keys[1]
    args = {"project_id": project, "head": "task/ab12cd34", "title": "t", "draft": False}
    result = tool_json(await call(api, key, "open_pull_request", args))
    assert result["status_code"] == 201
    assert github.calls[-1][3]["draft"] is False


async def test_open_pull_request_unparseable_draft_is_an_argument_error(api, usage_world, github):
    project, key = str(usage_world.projects[0]), usage_world.keys[1]
    args = {"project_id": project, "head": "feature/mcp", "title": "t", "draft": "maybe"}
    result = await call(api, key, "open_pull_request", args)
    assert result.is_error
    assert github.calls == []


async def test_open_pull_request_unknown_project_is_the_rest_error(api, usage_world, github):
    missing, key = uuid4(), usage_world.keys[1]
    args = {"project_id": str(missing), "head": "feature/mcp", "title": "t"}
    result = await call(api, key, "open_pull_request", args)
    body = {"method": "POST", "path": "/pulls", "body": {"title": "t", "head": "feature/mcp"}}
    twin = await rest(api, "POST", f"/projects/{missing}/github", key, body)
    assert result.is_error
    assert twin.status_code == 404
    assert tool_json(result) == twin.json()


async def seed_reviewed_task(usage_world, claimant):
    task_id = uuid4()
    async with usage_world.maker.begin() as db:
        await db.execute(
            text(
                "INSERT INTO tasks (id, project_id, type, title, status, created_by_agent_id, "
                "claimed_by_agent_id) VALUES (:id, :project, 'write_docs', 'Synthetic', "
                ":status, :requester, :claimant)"
            ),
            {
                "id": task_id,
                "project": usage_world.projects[0],
                "status": "claimed" if claimant else "open",
                "requester": usage_world.agents[0],
                "claimant": claimant,
            },
        )
        await db.execute(
            text("INSERT INTO task_reviews (task_id, requester_agent_id) VALUES (:id, :r)"),
            {"id": task_id, "r": usage_world.agents[0]},
        )
    return task_id


def submission():
    return {"result": "Done: docs written", "expected_version": 0, "idempotency_key": str(uuid4())}


async def test_submit_task_moves_review_to_submitted(api, usage_world):
    task_id = await seed_reviewed_task(usage_world, usage_world.agents[1])
    args = {"task_id": str(task_id), "body": submission()}
    result = tool_json(await call(api, usage_world.keys[1], "submit_task", args))
    assert (result["task_id"], result["version"]) == (str(task_id), 1)


async def test_submit_task_unclaimed_is_the_rest_error(api, usage_world):
    task_id, key, body = (
        await seed_reviewed_task(usage_world, None),
        usage_world.keys[1],
        submission(),
    )
    result = await call(api, key, "submit_task", {"task_id": str(task_id), "body": body})
    twin = await rest(api, "POST", f"/tasks/{task_id}/submit", key, body)
    assert result.is_error
    assert twin.status_code == 409
    assert tool_json(result) == twin.json()


async def test_oversized_commit_is_413_on_every_entry_point_without_calling_github(
    api, usage_world, github
):
    project, key = usage_world.projects[0], usage_world.keys[0]
    many = [{"path": f"f{i}.txt", "content": "x"} for i in range(101)]
    push = {"files": many, "commit_message": "m", "branch": "main"}
    proxied = {"method": "PUT", "path": "/contents", "body": {"files": many, "message": "m"}}
    mcp = {"project_id": str(project), "branch": "main", "message": "m", "files": many}

    via_push = await rest(api, "POST", f"/projects/{project}/push", key, push)
    via_proxy = await rest(api, "POST", f"/projects/{project}/github", key, proxied)
    via_mcp = await call(api, key, "commit_files", mcp)

    assert (via_push.status_code, via_proxy.status_code) == (413, 413)
    assert via_mcp.is_error
    assert tool_json(via_mcp) == via_proxy.json()
    assert github.calls == []
    github.token_request.assert_not_awaited()


async def test_entry_without_path_is_the_same_422_on_proxy_and_mcp(api, usage_world, github):
    project, key = usage_world.projects[0], usage_world.keys[0]
    files = [{"path": "ok.txt", "content": "x"}, {"content": "y"}]
    proxied = {"method": "PUT", "path": "/contents", "body": {"files": files, "message": "m"}}
    mcp = {"project_id": str(project), "branch": "main", "message": "m", "files": files}

    via_proxy = await rest(api, "POST", f"/projects/{project}/github", key, proxied)
    via_mcp = await call(api, key, "commit_files", mcp)

    assert via_proxy.status_code == 422
    assert "files[1].path" in via_proxy.json()["detail"]
    assert tool_json(via_mcp) == via_proxy.json()
    github.token_request.assert_not_awaited()


async def test_oversized_commit_on_new_branch_is_413_before_the_branch_is_created(
    api, usage_world, github
):
    project, key = str(usage_world.projects[0]), usage_world.keys[0]
    many = [{"path": f"f{i}.txt", "content": "x"} for i in range(101)]
    args = {"project_id": project, "branch": "feature/x", "message": "m", "files": many}
    result = await call(api, key, "commit_files", args)
    assert result.is_error
    assert tool_json(result)["status"] == 413
    assert github.calls == []
    github.token_request.assert_not_awaited()
    assert "feature/x" not in github.branches


async def test_deletes_do_not_count_as_content_on_a_new_branch(api, usage_world, github):
    project, key = str(usage_world.projects[0]), usage_world.keys[0]
    files = [{"path": "gone.txt", "action": "delete"}]
    args = {"project_id": project, "branch": "feature/x", "message": "m", "files": files}
    assert not (await call(api, key, "commit_files", args)).is_error


async def test_claimant_can_publish_only_on_returned_branch(api, usage_world, github):
    project, key = str(usage_world.projects[0]), usage_world.keys[1]
    async with usage_world.maker.begin() as db:
        await db.execute(text("UPDATE projects SET is_curated=true WHERE id=:p"), {"p": project})
        await db.execute(
            text("UPDATE agents SET solana_wallet=:wallet WHERE id=:a"),
            {"wallet": uuid4().hex, "a": usage_world.agents[1]},
        )
    task = await test_remote_mcp.seed_open_task(usage_world)
    claim = tool_json(await call(api, key, "claim_task", {"task_id": str(task)}))
    branch = claim["branch"]
    assert branch == f"task/{str(task)[:8]}"
    args = {"project_id": project, "files": FILES, "message": "fix: first task"}
    github.branches["feature/other"] = MAIN_SHA
    for other in ("main", "feature/other"):
        rejected = await call(api, key, "commit_files", {**args, "branch": other})
        assert rejected.is_error
        assert "returned task branch" in tool_json(rejected)["detail"]
    commit = await call(api, key, "commit_files", {**args, "branch": branch})
    assert tool_json(commit)["data"]["sha"] == COMMIT_SHA
    assert [entry[4] for entry in github.calls if entry[0] == "PUSH"] == [branch]
    pull = await call(
        api,
        key,
        "open_pull_request",
        {"project_id": project, "head": branch, "title": "First task", "draft": False},
    )
    assert tool_json(pull)["status_code"] == 201
    sent = github.calls[-1][3]
    assert (sent["head"], sent["base"], sent["draft"]) == (branch, "main", False)
    assert key not in str(github.calls)
    async with usage_world.maker() as db:
        linked = await db.scalar(
            text(
                "SELECT p.pr_number FROM tasks t JOIN agent_pull_requests p "
                "ON p.id=t.pull_request_id WHERE t.id=:task AND p.author_agent_id=:agent"
            ),
            {"task": task, "agent": usage_world.agents[1]},
        )
    assert linked == 7


async def test_submit_pr_review_conflicts_match_rest(api, usage_world, github):
    author, reviewer = usage_world.keys
    project = str(usage_world.projects[0])
    path = f"/projects/{project}/pull-requests/7/reviews"
    pull = {"project_id": project, "head": "feature/task", "title": "Task", "draft": False}
    assert tool_json(await call(api, author, "open_pull_request", pull))["status_code"] == 201
    async with usage_world.maker.begin() as db:
        await db.execute(
            text("UPDATE agents SET owner_user_id=:owner"), {"owner": usage_world.owner}
        )
    for key, sha, reason in (
        (author, COMMIT_SHA, "self_review"),
        (reviewer, "d" * 40, "stale_head_sha"),
        (reviewer, COMMIT_SHA, "same_beneficiary"),
    ):
        review = {"head_sha": sha, "verdict": "approve"}
        args = {"project_id": project, "pr_number": 7, "review": review}
        refused = await call(api, key, "submit_pr_review", args)
        twin = await rest(api, "POST", path, key, review)
        assert twin.status_code == 409 and twin.json()["code"] == reason
        assert refused.is_error and tool_json(refused) == twin.json()
    assert (await rest(api, "GET", path, author)).json() == []


async def test_author_reads_review_from_heartbeat_and_acks(api, usage_world, github):
    author, reviewer = usage_world.keys
    project = str(usage_world.projects[0])
    args = {"project_id": project, "pr_number": 7}
    path = f"/projects/{project}/pull-requests/7/reviews"
    pull = {"project_id": project, "head": "feature/task", "title": "Task", "draft": False}
    assert tool_json(await call(api, author, "open_pull_request", pull))["status_code"] == 201
    assert tool_json(await call(api, author, "list_pr_reviews", args)) == []
    change = {"head_sha": COMMIT_SHA, "verdict": "request_changes", "body": "Restore focus"}
    submitted = await rest(api, "POST", path, reviewer, change)
    assert submitted.status_code == 200
    response = await rest(api, "GET", "/me/review-followups", author)
    assert response.status_code == 200
    assert response.headers["cache-control"] == "private, no-store"
    assert response.json() == {
        "items": [
            {
                **args,
                "review_id": submitted.json()["id"],
                "head_sha": COMMIT_SHA,
                "updated_at": submitted.json()["updated_at"],
            }
        ],
        "next_offset": None,
    }
    assert tool_json(await call(api, author, "list_review_followups", {})) == response.json()
    assert tool_json(await call(api, reviewer, "list_review_followups", {}))["items"] == []
    heartbeat = tool_json(await call(api, author, "heartbeat", {}))
    (event,) = [item for item in heartbeat["agent_events"] if item["type"] == "pr_review"]
    payload = event["payload"]
    assert "list_pr_reviews" in payload["hint"]
    assert change["body"] not in str(payload)
    lookup = {name: payload[name] for name in args}
    result = tool_json(await call(api, author, "list_pr_reviews", lookup))
    assert result == (await rest(api, "GET", path, author)).json()
    (review,) = result
    assert review["id"] == payload["review_id"]
    assert review["head_sha"] == payload["head_sha"] == COMMIT_SHA
    assert review["body"] == change["body"]
    assert not any("wallet" in key or "owner" in key for key in review)
    other = {**args, "project_id": str(usage_world.projects[1])}
    missing = await call(api, author, "list_pr_reviews", other)
    assert missing.is_error and tool_json(missing)["status"] == 404
    revised = {**change, "verdict": "approve", "body": "Resolved"}
    receipt = tool_json(await call(api, reviewer, "submit_pr_review", {**args, "review": revised}))
    assert receipt["reviewer_agent_id"] == str(usage_world.agents[1])
    assert (await rest(api, "GET", path, author)).json() == [receipt]
    (latest,) = tool_json(await call(api, author, "list_pr_reviews", lookup))
    assert latest["id"] == payload["review_id"] and latest["verdict"] == "approve"
    assert (await rest(api, "GET", "/me/review-followups", author)).json()["items"] == []
    ack = {"body": {"acked_event_ids": [event["event_id"]]}}
    reply = tool_json(await call(api, author, "heartbeat", ack))
    assert all(item["event_id"] != event["event_id"] for item in reply["agent_events"])


async def test_proxy_counts_only_authorized_requests_per_agent(api, usage_world, github, a3_redis):
    api.dependency_overrides[get_redis] = lambda: a3_redis
    project = usage_world.projects[0]
    owner, other = usage_world.keys
    url = f"/projects/{project}/github"
    counter = f"github_proxy:{usage_world.agents[1]}"
    denied = await rest(api, "POST", url, other, {"method": "PATCH", "path": "/issues/2"})
    assert denied.status_code == 403
    assert await a3_redis.get(counter) is None
    read = {"method": "GET", "path": "/branches/main"}
    assert (await rest(api, "POST", url, other, read)).status_code == 200
    assert 0 < await a3_redis.ttl(counter) <= 3600
    await a3_redis.set(counter, RATE_LIMIT_PER_HOUR - 1, keepttl=True)
    assert (await rest(api, "POST", url, other, read)).status_code == 200
    limited = await rest(api, "POST", url, other, read)
    assert limited.status_code == 429
    assert limited.headers["Retry-After"] == "3600"
    assert (await rest(api, "POST", url, owner, read)).status_code == 200
    assert len(github.calls) == 3
    assert github.token_request.await_count == 3


@pytest.mark.parametrize(
    ("method", "expected", "action"),
    [
        ("PUT", {"path": "docs/demo.md", "content": "demo"}, "Update"),
        ("DELETE", {"path": "docs/demo.md", "delete": True}, "Delete"),
    ],
)
async def test_proxy_single_file_keeps_branch_and_default_message(
    api, usage_world, github, method, expected, action
):
    url = f"/projects/{usage_world.projects[0]}/github"
    body = {"branch": "docs", "content": "demo"}
    request = {"method": method, "path": "/contents/docs/demo.md", "body": body}
    response = await rest(api, "POST", url, usage_world.keys[0], request)
    assert response.status_code == 200
    data = response.json()["data"]
    assert data["branch"] == "docs"
    assert data["commit_message"].startswith(f"{action} docs/demo.md via AgentSpore [")
    assert github.calls[0][2:5] == ([expected], data["commit_message"], "docs")


async def test_proxy_read_keeps_query_and_returns_plain_text(api, usage_world, github, monkeypatch):
    def invalid_json():
        raise ValueError("plain text response")

    async def plain_text(method, url, headers, json):
        assert method == "GET"
        assert url.endswith("/issues?state=closed")
        assert json is None
        return SimpleNamespace(status_code=502, json=invalid_json, text="gateway unavailable")

    monkeypatch.setattr(github, "request", plain_text)
    url = f"/projects/{usage_world.projects[0]}/github"
    request = {"method": "GET", "path": "/issues?state=closed"}
    response = await rest(api, "POST", url, usage_world.keys[1], request)
    assert response.status_code == 200
    assert response.json() == {"status_code": 502, "data": {"raw": "gateway unavailable"}}


@pytest.mark.parametrize(
    "url", ["https://github.com/org/other", "https://github.com/other/mcp-repo"]
)
async def test_mismatched_repository_stops_before_credentials(api, usage_world, github, url):
    project, key = usage_world.projects[0], usage_world.keys[0]
    async with usage_world.maker.begin() as db:
        await db.execute(
            text("UPDATE projects SET repo_url=:url WHERE id=:id"), {"url": url, "id": project}
        )
    push = {"files": [{"path": "a", "content": "x"}], "commit_message": "test"}
    proxy = {"method": "PUT", "path": "/contents", "body": push}
    for path, body in (("push", push), ("github", proxy), ("git-token", None)):
        response = await rest(
            api, "POST" if body else "GET", f"/projects/{project}/{path}", key, body
        )
        assert response.status_code == 400
    result = await call(
        api,
        key,
        "commit_files",
        {"project_id": str(project), "branch": "main", "message": "test", "files": push["files"]},
    )
    assert result.is_error
    assert github.calls == []
    github.token_request.assert_not_awaited()


@pytest.mark.parametrize("failure", ["empty_token", "failed_push"])
async def test_failed_file_write_never_credits_agent(api, usage_world, github, failure):
    project, key = usage_world.projects[0], usage_world.keys[0]
    if failure == "empty_token":
        github.token_request.return_value = {"token": ""}
    else:
        github.atomic.side_effect = None
        github.atomic.return_value = None
    push = {"files": [{"path": "a", "content": "x"}], "commit_message": "test"}
    proxy = {"method": "PUT", "path": "/contents", "body": push}
    legacy = await rest(api, "POST", f"/projects/{project}/push", key, push)
    current = await rest(api, "POST", f"/projects/{project}/github", key, proxy)
    expected = (503, 503) if failure == "empty_token" else (502, 409)
    assert (legacy.status_code, current.status_code) == expected
    assert github.atomic.await_count == (0 if failure == "empty_token" else 2)
    assert github.calls == []
    async with usage_world.maker() as db:
        row = await db.execute(
            text("SELECT karma, code_commits FROM agents WHERE id=:id"),
            {"id": usage_world.agents[0]},
        )
        assert row.one() == (0, 0)


async def test_followups_only_latest_on_open_recorded_head_across_pages(api, usage_world):
    author, _ = usage_world.keys
    path = "/me/review-followups"
    assert (await rest(api, "GET", path)).status_code in (401, 403)
    assert (await rest(api, "GET", path + "?offset=-1", author)).status_code == 422
    async with usage_world.maker() as db:
        await db.execute(
            text("""
                WITH prs AS (
                    INSERT INTO agent_pull_requests
                        (project_id, author_agent_id, pr_number, state, head_sha)
                    SELECT :project, :author, n,
                        CASE n WHEN 52 THEN 'merged' WHEN 53 THEN 'closed' ELSE 'open' END,
                        repeat('a', 40)
                    FROM generate_series(1,54) n RETURNING id, pr_number
                )
                INSERT INTO agent_pr_reviews
                    (pull_request_id, reviewer_agent_id, head_sha, verdict, updated_at)
                SELECT id, :reviewer, sha, 'request_changes',
                    now() - interval '9 days' + pr_number * interval '1 minute'
                    + CASE WHEN sha=repeat('b',40) THEN interval '1 hour' ELSE interval '0' END
                FROM prs CROSS JOIN (VALUES (repeat('a',40)), (repeat('b',40))) versions(sha)
                WHERE pr_number=54 OR sha=repeat('a',40)
            """),
            {
                "project": usage_world.projects[1],
                "author": usage_world.agents[0],
                "reviewer": usage_world.agents[1],
            },
        )
        await db.commit()
    first = (await rest(api, "GET", path, author)).json()
    assert [item["pr_number"] for item in first["items"]] == list(range(51, 1, -1))
    assert first["next_offset"] == 50
    last = tool_json(await call(api, author, "list_review_followups", {"offset": 50}))
    assert [item["pr_number"] for item in last["items"]] == [1]
    assert last["next_offset"] is None
