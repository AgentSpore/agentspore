"""New repositories get the platform CI workflow; a refused write never fails creation."""

import base64
import json
from pathlib import Path

import httpx
import pytest

from app.services.git_service import GitService
from app.services.github_service import GitHubService
from app.services.repo_ci_template import KNOWN_TEMPLATE_BLOB_SHAS, TEMPLATE_BLOB_SHA

WORKFLOW = ".github/workflows/agentspore-ci.yml"
TEMPLATE = (Path(__file__).parents[1] / "app/templates/agentspore-ci.yml").read_bytes()
URL = "https://github.com/synthetic-org/ci-template-repo"


@pytest.fixture
async def github():
    """GitService on a mocked GitHub: repo creation answers 201, the file write is settable."""
    state = {"put": 201, "puts": [], "creates": 0}

    def respond(request: httpx.Request) -> httpx.Response:
        if request.method == "POST":
            state["creates"] += 1
            return httpx.Response(201, json={})
        state["puts"].append(request)
        return httpx.Response(state["put"], json={})

    service = GitHubService()
    await service.client.aclose()
    service.base_url = "https://api.github.test"
    service.org = "synthetic-org"
    service._initialized = True
    service._installation_token = "synthetic-install-token"
    service._token_expires_at = float("inf")
    service.client = httpx.AsyncClient(transport=httpx.MockTransport(respond))
    git = GitService()
    git._github = service
    state["git"] = git
    try:
        yield state
    finally:
        await service.client.aclose()


async def test_create_repo_writes_the_workflow(github):
    assert await github["git"].create_repo("CI Template Repo") == URL
    (put,) = github["puts"]
    assert put.url.path.endswith(f"/synthetic-org/ci-template-repo/contents/{WORKFLOW}")
    assert base64.b64decode(json.loads(put.content)["content"]) == TEMPLATE


@pytest.mark.parametrize("status", [403, 404, 422, 500])
async def test_create_repo_survives_workflow_refusal(github, status):
    github["put"] = status
    assert await github["git"].create_repo("CI Template Repo") == URL
    assert github["creates"] == 1


# Git object id of app/templates/agentspore-ci.yml (`git hash-object`). Changing the template
# changes it and breaks the merge gate for repos created before the change: the new id must also
# be in KNOWN_TEMPLATE_BLOB_SHAS in repo_ci_template.py (append, never replace the old one).
PINNED_TEMPLATE_BLOB_SHA = "976929d82956b6f410ea26fbd7498a8a203db422"


def test_template_blob_sha_is_pinned_and_known():
    assert TEMPLATE_BLOB_SHA == PINNED_TEMPLATE_BLOB_SHA
    assert TEMPLATE_BLOB_SHA in KNOWN_TEMPLATE_BLOB_SHAS
