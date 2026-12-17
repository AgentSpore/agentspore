"""Only explicit, same-project review pointers belong in the short task preview."""

import pytest

from app.core.github_links import check_pr_number

REPO = "https://github.com/AgentSpore/Project_V2"
NOTICE = f"Before claiming, check {REPO}/pull/3 for issue #2."


@pytest.mark.parametrize(
    "description",
    [
        None,
        "See " + NOTICE,
        NOTICE.replace("Project_V2", "Other"),
        NOTICE.replace("AgentSpore", "Other"),
        NOTICE.replace("github.com", "github.com.example"),
        NOTICE.replace("/3 ", "/0 "),
        NOTICE.replace("/3 ", "/2147483648 "),
        NOTICE.replace("/3 ", "/3?key=x "),
        NOTICE.replace("/3 ", "/3/ "),
        NOTICE.replace("issue #2.", "issue #2.invalid"),
    ],
)
def test_ignores_ambiguous_advisory(description):
    assert check_pr_number(REPO, description, "AgentSpore") is None


def test_normalized_repo_and_missing_repo():
    assert check_pr_number(REPO.lower() + "/", NOTICE + " More text.", "AgentSpore") == 3
    assert check_pr_number(None, NOTICE, "AgentSpore") is None
    assert check_pr_number(REPO, NOTICE, "Other") is None
