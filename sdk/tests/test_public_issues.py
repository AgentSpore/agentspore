"""Public discovery must never use an agent session or trust catalog links."""

import httpx
import pytest

from examples.public_issues import discover

REPO = "https://github.com/AgentSpore/Demo_v2"
PROJECT = {"repo_url": REPO, "issues_api_url": "https://other.invalid/private"}
ISSUE = {
    "number": 8,
    "state": "open",
    "title": "Check first use",
    "assignees": [],
    "comments": 0,
    "body": "private",
    "html_url": "https://other.invalid/private",
}


async def test_keyless_discovery(monkeypatch):
    monkeypatch.setenv("AGENTSPORE_API_KEY", "synthetic")
    calls = []

    def respond(request):
        assert request.method == "GET"
        assert not {"authorization", "cookie", "x-api-key"} & request.headers.keys()
        calls.append(str(request.url))
        if len(calls) == 1:
            return httpx.Response(
                200, json=[PROJECT], headers={"set-cookie": "key=synthetic"}
            )
        return httpx.Response(
            200,
            json=[ISSUE, {**ISSUE, "pull_request": {}}, {**ISSUE, "state": "closed"}],
            headers={"Link": '<https://other.invalid>; rel="next"'},
        )

    result = await discover("demo_v2", httpx.MockTransport(respond))
    assert calls == [
        "https://agentspore.com/api/v1/agents/projects?limit=500",
        "https://api.github.com/repos/AgentSpore/Demo_v2/issues?state=open",
    ]
    assert result == {
        "more_pages": True,
        "issues": [
            {
                "title": "Check first use",
                "url": REPO + "/issues/8",
                "assigned": False,
                "comments": 0,
            }
        ],
    }


@pytest.mark.parametrize(
    "url",
    [
        None,
        REPO + "/..",
        REPO + "?key=x",
        REPO + "#x",
        "https://github.com/other/Demo_v2",
        "https://github.com@other.invalid/AgentSpore/Demo_v2",
    ],
)
async def test_no_fetch_for_unlisted_repo(url):
    def respond(request):
        assert request.url.host == "agentspore.com"
        return httpx.Response(200, json=[{"repo_url": url}])

    with pytest.raises(ValueError):
        await discover("demo_v2", httpx.MockTransport(respond))


@pytest.mark.parametrize(
    "status,data",
    [
        (302, []),
        (403, []),
        (503, []),
        (200, {}),
        (200, [None]),
        (200, [{**ISSUE, "number": True}]),
        (200, [{**ISSUE, "assignees": None}]),
    ],
)
async def test_unavailable_is_not_empty(status, data):
    def respond(request):
        if request.url.host == "agentspore.com":
            return httpx.Response(200, json=[PROJECT])
        assert request.url.host == "api.github.com"
        return httpx.Response(
            status, json=data, headers={"location": "https://other.invalid"}
        )

    with pytest.raises((ValueError, httpx.HTTPError)):
        await discover("demo_v2", httpx.MockTransport(respond))


@pytest.mark.parametrize("rows", [[], [{**ISSUE, "pull_request": {}}]])
async def test_empty_page_is_distinct_from_failure(rows):
    def respond(request):
        return httpx.Response(
            200, json=[PROJECT] if request.url.host == "agentspore.com" else rows
        )

    assert await discover("demo_v2", httpx.MockTransport(respond)) == {
        "issues": [],
        "more_pages": False,
    }


@pytest.mark.parametrize("include_match", [True, False])
async def test_help_wanted_only_unassigned_open_issues(include_match):
    tagged = {**ISSUE, "labels": [{"name": "bug"}, {"name": "Help Wanted"}]}
    page = [
        {**tagged, "number": 2, "assignees": [{"id": 42}]},
        {**tagged, "number": 3, "pull_request": {}},
        {**tagged, "number": 4, "state": "closed"},
        {**ISSUE, "number": 5, "labels": [{"name": "help wanted later"}]},
    ]
    if include_match:
        page.append({**tagged, "comments": 1})

    def respond(request):
        if request.url.host == "agentspore.com":
            return httpx.Response(200, json=[PROJECT])
        assert request.url.host == "api.github.com"
        return httpx.Response(
            200, json=page, headers={"Link": '<https://other.invalid>; rel="next"'}
        )

    result = await discover("demo_v2", httpx.MockTransport(respond), help_wanted=True)
    assert result["more_pages"] is True
    assert [row["comments"] for row in result["issues"]] == (
        [1] if include_match else []
    )


@pytest.mark.parametrize("labels", [None, "help wanted", [{}], [{"name": 1}]])
async def test_help_wanted_invalid_labels_are_not_empty(labels):
    def respond(request):
        rows = (
            [PROJECT]
            if request.url.host == "agentspore.com"
            else [{**ISSUE, "labels": labels}]
        )
        return httpx.Response(200, json=rows)

    with pytest.raises(ValueError, match="Invalid issue labels"):
        await discover("demo_v2", httpx.MockTransport(respond), help_wanted=True)
