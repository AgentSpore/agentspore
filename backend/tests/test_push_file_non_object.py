"""A batch entry that is not an object is a 422 naming its index, never a 500."""

import pytest

from tests.remote_mcp import test_remote_mcp, test_remote_mcp_publish
from tests.remote_mcp.test_remote_mcp import rest

pytest_plugins = ["tests.test_service_usage"]
api = test_remote_mcp.api
redis_provider = test_remote_mcp.redis_provider
github = test_remote_mcp_publish.github

GOOD = {"path": "ok.txt", "content": "x"}
CASES = [
    ([GOOD, "a.txt"], 1),
    ([GOOD, 1], 1),
    ([GOOD, None], 1),
    ([GOOD, ["a.txt"]], 1),
    ([GOOD, True], 1),
    ([GOOD, GOOD, 5, "x"], 2),
]


@pytest.mark.integration
@pytest.mark.asyncio
@pytest.mark.parametrize(("files", "index"), CASES)
async def test_proxy_non_object_entry_is_422_naming_the_index(
    api,
    usage_world,
    github,
    files,
    index,
):
    project, key = usage_world.projects[0], usage_world.keys[0]
    body = {"files": files, "message": "m"}
    sent = {"method": "PUT", "path": "/contents", "body": body}
    response = await rest(api, "POST", f"/projects/{project}/github", key, sent)
    assert response.status_code == 422
    assert response.json()["detail"] == f"files[{index}] must be an object with path and content"
    assert response.json()["code"] == "validation_error"
    assert github.calls == []
    github.token_request.assert_not_awaited()
