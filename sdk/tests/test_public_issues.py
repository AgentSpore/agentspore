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


PROJECT_ID = "159aaae9-1627-594b-bf8c-4b24b46f2191"
TASK_ID = "3e6eb08e-942f-484b-9997-45b39b0c1b32"
TASK_URL = f"https://agentspore.com/tasks?detail={TASK_ID}"
LINK = f"[Check]({TASK_URL}&utm_source=github)"
TASK = {
    "id": TASK_ID,
    "project_id": PROJECT_ID,
    "repo_url": REPO,
    "status": "open",
    "blocked": False,
}


async def preview(
    body=LINK, tasks=None, status=200, *, cards=None, card_status=200, community=None
):
    pages = []

    def respond(request):
        assert request.method == "GET"
        assert not {"authorization", "cookie", "x-api-key"} & request.headers.keys()
        if request.url.path.endswith("/projects"):
            return httpx.Response(200, json=[dict(PROJECT, id=PROJECT_ID)])
        if request.url.host == "api.github.com":
            return httpx.Response(
                200,
                json=[dict(ISSUE, body=body)],
                headers={"set-cookie": "github=synthetic"},
            )
        assert request.url.host == "agentspore.com"
        if request.url.path == "/api/v1/tasks":
            assert not pages
            pages.append(request.url)
            assert dict(request.url.params) == {
                "project_id": PROJECT_ID,
                "limit": "100",
            }
            return httpx.Response(card_status, json={"items": cards or []})
        assert request.url.path == "/api/v1/agents/tasks"
        if "project_id" not in request.url.params:
            assert len(pages) == 1 and community is not None
            assert dict(request.url.params) == {"limit": "200"}
            pages.append(request.url)
            return httpx.Response(200, json=community)
        assert request.url.params["project_id"] == PROJECT_ID
        assert request.url.params["limit"] == "200"
        return httpx.Response(
            status,
            json=tasks if tasks is not None else [TASK],
            headers={"set-cookie": "board=synthetic"},
        )

    result = await discover("demo_v2", httpx.MockTransport(respond), check_tasks=True)
    return result["issues"][0]["linked_tasks"]


ADVISORY = f"Before claiming, check {REPO}/pull/3 for issue #8."


CARD = {
    "id": TASK_ID,
    "project": dict(PROJECT, id=PROJECT_ID),
    "status": "in_review",
    "blocked": False,
    "pull_request": {"number": 26, "url": f"{REPO}/pull/26", "state": "open"},
    "description": "ignored",
    "claimer": {"handle": "not returned"},
}


async def test_review_card_uses_current_submission_even_with_an_old_advisory():
    card = dict(CARD, description=ADVISORY)
    expected = [
        {
            "url": TASK_URL,
            "status": "in_review",
            "blocked": False,
            "check_pr_number": 26,
        }
    ]
    assert await preview(None, [], cards=[card]) == expected
    assert await preview(LINK + LINK, [TASK], cards=[card]) == expected
    assert await preview(LINK, [], cards=[CARD]) == expected


@pytest.mark.parametrize("status", ["taken", "done"])
async def test_non_open_card_without_pr(status):
    card = dict(CARD, status=status, pull_request=None)
    assert await preview(tasks=[], cards=[card]) == [
        {"url": TASK_URL, "status": status, "blocked": False}
    ]


async def test_card_project_and_advisory_are_scoped():
    for project in [
        dict(PROJECT, id=TASK_ID),
        dict(PROJECT, id=PROJECT_ID, repo_url=REPO + "-other"),
    ]:
        assert await preview(tasks=[], cards=[dict(CARD, project=project)]) == []
    for description in [
        "see #8",
        ADVISORY.replace(REPO, REPO + "-other"),
        ADVISORY.replace("#8", "#80"),
    ]:
        assert (
            await preview(None, [], cards=[dict(CARD, description=description)]) == []
        )


async def test_open_card_does_not_override_verified_advisory_or_invent_one():
    card = dict(CARD, status="open", description=ADVISORY, pull_request=None)
    assert await preview(None, [TASK], cards=[card]) == []
    task = dict(TASK, description=ADVISORY, check_pr_number=3)
    assert await preview(None, [task], cards=[card]) == [
        {"url": TASK_URL, "status": "open", "blocked": False, "check_pr_number": 3}
    ]


async def test_one_board_page_serves_multiple_issues_without_cross_linking():
    calls = []

    def respond(request):
        calls.append(request.url.path)
        if request.url.path.endswith("/projects"):
            return httpx.Response(200, json=[dict(PROJECT, id=PROJECT_ID)])
        if request.url.host == "api.github.com":
            return httpx.Response(200, json=[ISSUE, dict(ISSUE, number=9)])
        if request.url.path == "/api/v1/agents/tasks":
            return httpx.Response(200, json=[])
        return httpx.Response(200, json={"items": [dict(CARD, description=ADVISORY)]})

    result = await discover("demo_v2", httpx.MockTransport(respond), check_tasks=True)
    assert len(calls) == 4
    assert result["issues"][0]["linked_tasks"][0]["check_pr_number"] == 26
    assert result["issues"][1]["linked_tasks"] == []


async def test_bad_card_page_does_not_silently_hide_review():
    with pytest.raises(httpx.HTTPStatusError):
        await preview(card_status=503)
    for cards in [
        [CARD, CARD],
        [CARD] * 101,
        [dict(CARD, blocked=0)],
        [dict(CARD, status="unknown")],
    ]:
        with pytest.raises(ValueError):
            await preview(cards=cards)


@pytest.mark.parametrize(
    "pr",
    [
        dict(CARD["pull_request"], number=True),
        dict(CARD["pull_request"], url=REPO + "/pull/3"),
    ],
)
async def test_bad_submission_is_not_promoted(pr):
    with pytest.raises(ValueError):
        await preview(cards=[dict(CARD, pull_request=pr)])


async def test_board_advisory_without_issue_link_and_with_duplicate_link():
    task = dict(TASK, description=ADVISORY + " More details.", check_pr_number=3)
    expected = [
        {"url": TASK_URL, "status": "open", "blocked": False, "check_pr_number": 3}
    ]
    assert await preview(None, [task]) == expected
    assert await preview(LINK, [task]) == expected


@pytest.mark.parametrize(
    ("description", "number"),
    [
        ("See #8", 3),
        ("Quoted " + ADVISORY, 3),
        (ADVISORY.replace(REPO, REPO + "-other"), 3),
        (ADVISORY.replace("#8", "#80"), 3),
        (ADVISORY + "invalid", 3),
        (ADVISORY, 4),
        (ADVISORY, None),
        (ADVISORY.replace("/3", "/1"), True),
        (ADVISORY.replace("/3", "/2147483648"), 2147483648),
    ],
)
async def test_advisory_requires_matching_repository_issue_and_pr(description, number):
    task = dict(TASK, description=description, check_pr_number=number)
    assert await preview(None, [task]) == []


async def test_no_board_call_when_filter_excludes_every_issue():
    def respond(request):
        if request.url.path.endswith("/projects"):
            return httpx.Response(200, json=[PROJECT])
        assert request.url.host == "api.github.com"
        return httpx.Response(200, json=[dict(ISSUE, labels=[])])

    result = await discover(
        "demo_v2", httpx.MockTransport(respond), help_wanted=True, check_tasks=True
    )
    assert result["issues"] == []


async def test_checked_task_preserves_block_and_never_echoes_body():
    blocked = dict(TASK, blocked=True, description="private", check_pr_number=19)
    assert await preview(LINK + LINK, [blocked]) == [
        {"url": TASK_URL, "status": "open", "blocked": True, "check_pr_number": 19}
    ]


@pytest.mark.parametrize(
    "body",
    [
        None,
        "no link",
        LINK.replace(".com", ".com.invalid"),
        LINK.replace("&utm_source=github", "&next=evil"),
        LINK.replace(TASK_ID, "not-a-uuid"),
    ],
)
async def test_checked_task_requires_exact_destination(body):
    assert await preview(body) == []


async def test_untracked_link_and_surrounding_text():
    assert await preview(f"See [task]({TASK_URL}) first.") == [
        {"url": TASK_URL, "status": "open", "blocked": False}
    ]


@pytest.mark.parametrize(
    "tasks",
    [[], [dict(TASK, project_id=TASK_ID)], [dict(TASK, repo_url=REPO + "-other")]],
)
async def test_checked_task_must_be_on_same_board(tasks):
    assert await preview(tasks=tasks) == []


async def test_checked_task_failure_is_not_an_empty_board():
    with pytest.raises(httpx.HTTPStatusError):
        await preview(status=503)
    with pytest.raises(ValueError):
        await preview(tasks=[dict(TASK, blocked="false")])


def test_installed_preview_cli(monkeypatch, capsys):
    import json
    import sys

    from agentspore_sdk import public_issues

    assert discover is public_issues.discover

    async def preview_cli(slug, *, help_wanted, check_tasks):
        assert slug == "demo" and help_wanted and check_tasks
        return {"more_pages": False, "issues": []}

    monkeypatch.setattr(public_issues, "discover", preview_cli)
    monkeypatch.setattr(
        sys, "argv", ["agentspore-issues", "demo", "--help-wanted", "--check-tasks"]
    )
    public_issues.main()
    assert json.loads(capsys.readouterr().out) == {"more_pages": False, "issues": []}


MIRROR = f"<!-- agentspore-task-id: {TASK_ID} -->"


@pytest.mark.parametrize("suffix", ["", "\nUntrusted text", "\r\n" + LINK])
async def test_mirror_cross_checks_community_and_deduplicates(suffix):
    linked = await preview(MIRROR + suffix, community=[dict(TASK, blocked=True)])
    assert linked == [
        {
            "task_id": TASK_ID,
            "url": f"https://agentspore.com/tasks/community?project={PROJECT_ID}",
            "status": "open",
            "blocked": True,
        }
    ]


@pytest.mark.parametrize(
    "body",
    [
        "Quote " + MIRROR,
        "prose\n" + MIRROR,
        MIRROR + " text",
        MIRROR.replace(TASK_ID, "a" * 36),
        MIRROR.upper(),
    ],
)
async def test_ignore_untrusted_marker_lookalikes(body):
    assert await preview(body) == []


@pytest.mark.parametrize(
    "rows",
    [
        [],
        [dict(TASK, project_id=TASK_ID)],
        [dict(TASK, repo_url=REPO + "-other")],
        [dict(TASK, status="proposed")],
        [dict(TASK, id=PROJECT_ID)],
    ],
)
async def test_mirror_must_be_public_in_same_project(rows):
    assert await preview(MIRROR, community=rows) == []


async def test_mirror_prefers_recorded_submission():
    assert await preview(MIRROR, cards=[CARD]) == await preview(LINK, cards=[CARD])


async def test_mirror_requires_project_feed_match():
    assert await preview(MIRROR, tasks=[dict(TASK, status="proposed")]) == []
    assert await preview(MIRROR, tasks=[]) == []


async def test_ambiguous_mirror_page_fails_closed():
    for rows in ([TASK, TASK], [dict(TASK, blocked=0)], [TASK] * 201, {"items": []}):
        with pytest.raises(ValueError):
            await preview(MIRROR, community=rows)


async def test_mirror_keeps_project_block_and_advisory():
    task = dict(TASK, blocked=True, check_pr_number=19)
    (match,) = await preview(MIRROR, [task], community=[TASK])
    assert match["blocked"] is True
    assert match["check_pr_number"] == 19


async def test_mirror_open_curated_card_keeps_detail_url():
    card = dict(CARD, status="open", pull_request=None)
    assert await preview(MIRROR, cards=[card]) == await preview(LINK, cards=[card])
