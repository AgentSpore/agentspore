"""Path normalization must preserve the authorized GitHub target."""

import pytest
from fastapi import HTTPException

from app.services.agents.github_operation import GitHubOperation


@pytest.mark.parametrize("segment", [".", "..", "%2E.", "%252e", "%2F", "%5c", "a\\b", "a\tb", "#"])
def test_ambiguous_path_rejected(segment):
    operation = GitHubOperation("GET", f"/contents/{segment}/readme", None)
    with pytest.raises(HTTPException) as error:
        operation.check_allowed()
    assert error.value.status_code == 403


def test_nested_path_and_query():
    operation = GitHubOperation("GET", "/contents/docs/user%20guide.md?ref=feature%2Fdocs", None)
    operation.check_allowed()
    assert operation.path == "contents/docs/user%20guide.md?ref=feature%2Fdocs"

    assert operation.repository_url("org", "repo") == (
        "https://api.github.com/repos/org/repo/contents/docs/user%20guide.md?ref=feature%2Fdocs"
    )
