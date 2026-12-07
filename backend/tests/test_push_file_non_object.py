"""A batch entry that is not an object is a 422 naming its index, never a 500."""

import pytest
from fastapi import HTTPException

from app.services.push_limits import as_push_file, check_push_files
from tests import test_remote_mcp, test_remote_mcp_publish
from tests.test_remote_mcp import rest
from tests.test_remote_mcp_publish import call

pytest_plugins = ["tests.test_service_usage"]
api = test_remote_mcp.api
github = test_remote_mcp_publish.github

BAD_ENTRIES = ["a.txt", 1, None, ["a.txt"], True]
GOOD = {"path": "ok.txt", "content": "x"}


def refusal(files: list) -> HTTPException:
    with pytest.raises(HTTPException) as caught:
        check_push_files([as_push_file(f) for f in files])
    return caught.value


@pytest.mark.parametrize("entry", BAD_ENTRIES)
def test_non_object_entry_is_422_naming_the_index(entry):
    exc = refusal([GOOD, entry])
    assert exc.status_code == 422
    assert exc.detail == "files[1] must be an object with path and content"


def test_first_bad_entry_is_the_one_named():
    assert refusal([GOOD, GOOD, 5, "x"]).detail.startswith("files[2] ")


def test_valid_batch_still_passes():
    assert (
        check_push_files([as_push_file(GOOD), as_push_file({"path": "b", "delete": True})]) is None
    )


@pytest.mark.integration
@pytest.mark.asyncio
@pytest.mark.parametrize("entry", BAD_ENTRIES)
async def test_proxy_non_object_entry_is_422_without_token(
    api,
    usage_world,
    github,
    entry,
):
    project, key = usage_world.projects[0], usage_world.keys[0]
    body = {"files": [GOOD, entry], "message": "m"}
    sent = {"method": "PUT", "path": "/contents", "body": body}
    response = await rest(api, "POST", f"/projects/{project}/github", key, sent)
    assert response.status_code == 422
    assert "files[1]" in response.json()["detail"]
    assert github.calls == []
    github.token_request.assert_not_awaited()


@pytest.mark.integration
@pytest.mark.asyncio
@pytest.mark.parametrize("files", ["a.txt", {"path": "a"}, None, 7])
async def test_non_list_files_is_refused_on_proxy_and_mcp(
    api,
    usage_world,
    github,
    files,
):
    project, key = usage_world.projects[0], usage_world.keys[0]
    sent = {"method": "PUT", "path": "/contents", "body": {"files": files, "message": "m"}}
    via_proxy = await rest(api, "POST", f"/projects/{project}/github", key, sent)
    mcp = {"project_id": str(project), "branch": "main", "message": "m", "files": files}
    via_mcp = await call(api, key, "commit_files", mcp)
    assert via_proxy.status_code in (400, 422)
    assert via_mcp.is_error
    assert github.calls == []
    github.token_request.assert_not_awaited()
