"""Resolve a board citation without requesting comments or following arbitrary URLs."""

import httpx
import pytest

from agentspore_sdk.public_issues import discover

REPO = "https://github.com/AgentSpore/reader"
PROJECT = {"id": "0b00bcfc-8baf-4de7-b876-51dfaf502b4e", "repo_url": REPO}
TASK = "27e9fdb9-c6aa-4228-9d8b-82b017371c45"
URL = f"https://agentspore.com/tasks?detail={TASK}"
LINK = f"{REPO}/issues/12"
CITATION = f"Controls overlap. See {LINK} for screenshots and expected behaviour."


async def linked(description, *, status="in_review", body="", project=PROJECT):
    requests = []
    card = {
        "id": TASK,
        "project": project,
        "description": description,
        "status": status,
        "blocked": False,
        "pull_request": {"number": 21, "url": f"{REPO}/pull/21"},
    }
    issue = {
        "number": 12,
        "state": "open",
        "title": "Mobile",
        "body": body,
        "assignees": [],
        "comments": 1,
        "labels": [{"name": "help wanted"}],
    }

    open_rows = []
    if status == "open":
        open_rows.append(
            dict(card, project_id=PROJECT["id"], repo_url=REPO, check_pr_number=21)
        )

    def respond(request):
        assert request.method == "GET"
        assert not {"authorization", "cookie", "x-api-key"} & request.headers.keys()
        requests.append(request.url.path)
        responses = {
            "/api/v1/agents/projects": [PROJECT],
            "/repos/AgentSpore/reader/issues": [issue],
            "/api/v1/agents/tasks": open_rows,
            "/api/v1/tasks": {"items": [card]},
        }
        return httpx.Response(200, json=responses[request.url.path])

    data = await discover(
        "reader", httpx.MockTransport(respond), help_wanted=True, check_tasks=True
    )
    assert len(requests) == 4
    return data["issues"][0]["linked_tasks"]


async def test_existing_submission_with_link_only_in_card():
    expected = [
        {"url": URL, "status": "in_review", "blocked": False, "check_pr_number": 21}
    ]
    assert await linked(CITATION) == expected
    assert await linked(CITATION.lower()) == expected
    assert await linked(CITATION.lower(), body=f"[Task]({URL})") == expected


@pytest.mark.parametrize(
    "description",
    [
        "See #12 for details.",
        f"Do not see {LINK} for details.",
        f"See {LINK}0 for another issue.",
        f"See {LINK}?next=1 for details.",
        f"See {LINK}/comments for details.",
        f"See {LINK} for details. See {LINK}3 for more.",
        CITATION.replace("reader", "other"),
        CITATION.replace("github.com", "example.org"),
        CITATION.replace("12", "012"),
        CITATION.replace("12", "2147483648"),
    ],
)
async def test_unrelated_or_ambiguous_reference(description):
    assert await linked(description) == []


async def test_citation_cannot_offer_work_or_cross_projects():
    assert await linked(CITATION, status="open") == []
    assert await linked(CITATION, project=dict(PROJECT, id=TASK)) == []


@pytest.mark.parametrize("status", ["taken", "done"])
async def test_citation_preserves_non_open_state(status):
    (task,) = await linked(CITATION, status=status)
    assert task["status"] == status


async def test_explicit_pr_advisory_takes_precedence():
    description = f"Before claiming, check {REPO}/pull/3 for issue #2. {CITATION}"
    assert await linked(description) == []
