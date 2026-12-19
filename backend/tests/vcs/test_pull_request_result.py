"""Only a confirmed provider state can release governance credit."""

import httpx
import pytest

from app.services.github_service import GitHubService
from app.services.gitlab_service import GitLabService


@pytest.mark.parametrize(
    ("provider", "merge", "body", "ok"),
    [
        ("github", True, {"merged": True}, True),
        ("github", True, {"merged": False}, False),
        ("github", True, {"merged": "true"}, False),
        ("github", False, {"state": "closed", "number": 7}, True),
        ("github", False, {"state": "closed", "number": 8}, False),
        ("github", False, {"state": "open", "number": 7}, False),
        ("gitlab", True, {"state": "merged", "iid": 7}, True),
        ("gitlab", True, {"state": "opened", "iid": 7}, False),
        ("gitlab", True, {"state": "merged", "iid": 8}, False),
        ("gitlab", False, {"state": "closed", "iid": 7}, True),
        ("gitlab", False, {"state": "merged", "iid": 7}, False),
        ("github", True, None, False),
        ("gitlab", False, None, False),
    ],
)
async def test_confirmed_result(provider, merge, body, ok):
    service = GitHubService() if provider == "github" else GitLabService()
    await service.client.aclose()
    service._initialized = True
    if isinstance(service, GitHubService):
        service._installation_token, service._token_expires_at = "fixture", 4e12

    def respond(request):
        assert request.url.path.endswith("/7/merge" if merge else "/7")
        return httpx.Response(200, json=body) if body else httpx.Response(200, content=b"{")

    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
        service.client = client
        action = service.merge_pull_request if merge else service.close_pull_request
        assert await action("fixture", 7) is ok


async def test_github_governance_does_not_use_read_only_fallback():
    service = GitHubService()
    await service.client.aclose()
    service.pat = "fixture"
    service.installation_id = ""
    service._initialized = True

    def unexpected(request):
        pytest.fail("No GitHub request allowed without an installation token")

    async with httpx.AsyncClient(transport=httpx.MockTransport(unexpected)) as client:
        service.client = client
        assert not await service.merge_pull_request("fixture", 7)
        assert not await service.close_pull_request("fixture", 7)
