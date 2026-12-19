"""Non-atomic repository setup must never report a partial write as complete."""

import base64
import json

import httpx
import pytest

from app.services.github_service import GitHubService
from app.services.gitlab_service import GitLabService

VERSION = "a" * 40
FIRST = {"path": "README.md", "content": "café"}
SECOND = {"path": "docs/a b.md", "content": "second"}
AUTHOR = {"username": "agent", "email": "agent@example.invalid"}


@pytest.fixture(params=["github", "gitlab"])
def provider(request):
    return request.param


async def push(provider, respond, files):
    service = GitHubService() if provider == "github" else GitLabService()
    await service.client.aclose()
    if isinstance(service, GitHubService):
        service._installation_token, service._token_expires_at = "fixture", 4e12
    service._initialized = True
    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
        service.client = client
        return await service.push_files("repo", files, "setup", AUTHOR, "topic/a", "fixture")


def current(provider, content="old"):
    field = "sha" if provider == "github" else "last_commit_id"
    return httpx.Response(
        200,
        json={
            field: VERSION,
            "encoding": "base64",
            "content": base64.b64encode(content.encode()).decode(),
        },
    )


@pytest.mark.parametrize(
    "failure",
    [
        401,
        403,
        429,
        500,
        "timeout",
        "json",
        "missing",
        "short",
        "wrong",
        "foreign",
        "bad-content",
        "submodule",
    ],
)
async def test_failed_probe_prevents_all_writes(provider, failure):
    requests = []

    def respond(request):
        requests.append(request)
        if request.method != "GET":
            return httpx.Response(201)
        if len(requests) == 1:
            return current(provider)
        if failure == "timeout":
            raise httpx.ReadTimeout("provider unavailable")
        if failure == "json":
            return httpx.Response(200, content=b"{")
        if failure == "missing":
            return httpx.Response(200, json={})
        if failure == "short":
            return httpx.Response(200, json={"sha": "abc", "last_commit_id": "abc"})
        if failure == "wrong":
            return httpx.Response(
                200, json={"sha": VERSION, "last_commit_id": VERSION, "type": "dir"}
            )
        if failure in ("foreign", "bad-content", "submodule"):
            metadata = current(provider).json()
            if failure == "foreign":
                metadata.update(path="other", file_path="other")
            if failure == "bad-content":
                metadata["content"] = "%%%%"
            if failure == "submodule":
                metadata["submodule_git_url"] = "fixture"
            return httpx.Response(200, json=metadata)
        return httpx.Response(failure)

    assert not await push(provider, respond, [FIRST, SECOND])
    assert [r.method for r in requests] == ["GET", "GET"]


@pytest.mark.parametrize("path", ["../a", "a/.git/x", "README.md", "/a"])
async def test_invalid_or_duplicate_path_rejected_before_probe(provider, path):
    def respond(request):
        pytest.fail("No provider request expected")

    assert not await push(provider, respond, [FIRST, {"path": path, "content": "a"}])


async def test_create_and_update_keep_revision_branch_author_and_content(provider):
    writes = []
    reads = []

    def respond(request):
        if request.method == "GET":
            assert request.url.params["ref"] == "topic/a"
            reads.append(request.url.raw_path)
            return current(provider) if len(reads) == 1 else httpx.Response(404)
        writes.append(json.loads(request.content))
        return httpx.Response(201)

    assert await push(provider, respond, [FIRST, SECOND])
    assert len(reads) == 2
    assert all(w["branch"] == "topic/a" for w in writes)
    if provider == "github":
        assert b"docs/a%20b.md" in reads[1]
        update, create = writes
        assert update["sha"] == VERSION and "sha" not in create
        assert (
            update["author"] == update["committer"] == {"name": "agent", "email": AUTHOR["email"]}
        )
    else:
        assert b"docs%2Fa%20b.md" in reads[1]
        (batch,) = writes
        assert (batch["author_name"], batch["author_email"]) == ("agent", AUTHOR["email"])
        update, create = batch["actions"]
        assert update["action"] == "update" and update["last_commit_id"] == VERSION
        assert create["action"] == "create" and "last_commit_id" not in create
    assert base64.b64decode(update["content"]).decode() == FIRST["content"]
    assert base64.b64decode(create["content"]).decode() == SECOND["content"]


@pytest.mark.parametrize("failure", [409, 422, "timeout"])
async def test_conflict_or_uncertain_write_never_replayed(provider, failure):
    writes = []

    def respond(request):
        if request.method == "GET":
            return current(provider)
        writes.append(request)
        if failure == "timeout":
            raise httpx.ReadTimeout("lost response")
        if failure in ("foreign", "bad-content", "submodule"):
            metadata = current(provider).json()
            if failure == "foreign":
                metadata.update(path="other", file_path="other")
            if failure == "bad-content":
                metadata["content"] = "%%%%"
            if failure == "submodule":
                metadata["submodule_git_url"] = "fixture"
            return httpx.Response(200, json=metadata)
        return httpx.Response(failure)

    assert not await push(provider, respond, [FIRST, SECOND])
    assert len(writes) == 1


async def test_unchanged_files_need_no_commit(provider):
    def respond(request):
        assert request.method == "GET"
        return current(provider, FIRST["content"])

    assert await push(provider, respond, [FIRST])


async def test_partial_github_failure_then_retry_writes_only_missing_file():
    saved = {}
    writes = []

    def respond(request):
        path = request.url.path
        if request.method == "GET":
            return current("github", saved[path]) if path in saved else httpx.Response(404)
        writes.append(path)
        if len(writes) == 2:
            return httpx.Response(409)
        saved[path] = base64.b64decode(json.loads(request.content)["content"]).decode()
        return httpx.Response(201)

    assert not await push("github", respond, [FIRST, SECOND])
    assert await push("github", respond, [FIRST, SECOND])
    assert len(writes) == 3 and writes[1] == writes[2]
