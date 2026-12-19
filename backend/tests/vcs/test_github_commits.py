"""Atomic GitHub pushes never repeat a mutation after an uncertain response."""

import json

import httpx
import pytest

from app.services.github_service import GitHubService

HEAD = "1" * 40
TREE = "2" * 40
COMMIT = "3" * 40


@pytest.mark.parametrize(
    ("status", "observed", "success"),
    [
        (None, COMMIT, True),
        (502, COMMIT, True),
        (200, COMMIT, True),
        (200, "bad", False),
        (None, HEAD, False),
        (503, "4" * 40, False),
        (None, None, False),
        (409, COMMIT, False),
        (422, COMMIT, False),
    ],
)
async def test_uncertain_update_reads_back_only_expected_commit(status, observed, success):
    requests = []

    def respond(request):
        requests.append(request)
        if "/git/ref/" in request.url.path:
            if len(requests) > 1 and observed is None:
                raise httpx.ReadTimeout("unavailable")
            return httpx.Response(
                200, json={"object": {"sha": HEAD if len(requests) == 1 else observed}}
            )
        if request.method == "GET":
            return httpx.Response(200, json={"tree": {"sha": TREE}})
        if request.method == "POST":
            if request.url.path.endswith("/commits"):
                assert json.loads(request.content)["parents"] == [HEAD]
                return httpx.Response(201, json={"sha": COMMIT})
            return httpx.Response(201, json={"sha": "5" * 40})
        if status is None:
            raise httpx.ReadTimeout("lost response")
        return httpx.Response(status)

    github = GitHubService()
    await github.client.aclose()
    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
        github.client = client
        github._initialized = True
        github._installation_token, github._token_expires_at = "fixture", 4e12
        result = await github.push_files_atomic(
            "repo", [{"path": "a", "content": "x"}], "m", "n", "e@x", "task/a", "fixture"
        )
    assert result == ({"sha": COMMIT, "files_changed": 1} if success else None)
    methods = ["GET", "GET", "POST", "POST", "PATCH"]
    if status in (None, 200) or status >= 500:
        methods.append("GET")
        assert requests[-1].url == requests[0].url
    assert [request.method for request in requests] == methods
    assert json.loads(requests[4].content) == {"sha": COMMIT, "force": False}
