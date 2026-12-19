"""Choose a repository before querying GitHub or the task board."""

import json
import sys

import httpx
import pytest

from agentspore_sdk import public_issues as cli


def project(slug, status="active"):
    return {
        "repo_url": f"https://github.com/AgentSpore/{slug}",
        "status": status,
        "title": "do not relay",
        "issues_url": "https://other.invalid",
    }


async def test_catalog_only_one_public_request(monkeypatch):
    monkeypatch.setenv("AGENTSPORE_API_KEY", "synthetic")
    requests = []

    def respond(request):
        requests.append(request)
        return httpx.Response(
            200,
            json=[
                project("Demo/"),
                project("HIST", "historical"),
                project("off", "archived"),
                project("bad", "unknown"),
                project("a", "deployed"),
                project("b", "building"),
                project("c", "submitted"),
                project(".."),
                project("a?q=x"),
                {"repo_url": "https://github.com/other/demo", "status": "active"},
                {"status": "building"},
                {"repo_url": None},
                project("demo"),
            ],
        )

    assert await cli.list_projects(httpx.MockTransport(respond)) == {
        "limit_reached": False,
        "projects": [
            {"slug": slug, "status": status}
            for slug, status in (
                ("a", "deployed"),
                ("b", "building"),
                ("c", "submitted"),
                ("demo", "active"),
            )
        ],
    }
    (request,) = requests
    assert request.method == "GET"
    assert str(request.url) == "https://agentspore.com/api/v1/agents/projects?limit=500"
    assert not {"authorization", "cookie", "x-api-key"} & request.headers.keys()


@pytest.mark.parametrize("size", [0, 500])
async def test_limit_counts_rows_before_filtering(size):
    transport = httpx.MockTransport(lambda _: httpx.Response(200, json=[{}] * size))
    assert await cli.list_projects(transport) == {
        "projects": [],
        "limit_reached": size == 500,
    }


@pytest.mark.parametrize("payload", [{}, [False], [{}] * 501])
async def test_bad_catalog(payload):
    with pytest.raises(ValueError):
        await cli.list_projects(
            httpx.MockTransport(lambda _: httpx.Response(200, json=payload))
        )


@pytest.mark.parametrize(
    "flags",
    [
        [],
        ["--projects", "demo"],
        ["--projects", "--help-wanted"],
        ["--projects", "--check-tasks"],
    ],
)
def test_bad_flags_before_network(monkeypatch, flags):
    monkeypatch.setattr(sys, "argv", ["agentspore-issues", *flags])
    monkeypatch.setattr(cli.asyncio, "run", lambda _: pytest.fail("unexpected network"))
    with pytest.raises(SystemExit) as exc:
        cli.main()
    assert exc.value.code == 2


def test_projects_cli(monkeypatch, capsys):
    async def catalog():
        return {"projects": [], "limit_reached": False}

    monkeypatch.setattr(sys, "argv", ["agentspore-issues", "--projects"])
    monkeypatch.setattr(cli, "list_projects", catalog)
    cli.main()
    assert json.loads(capsys.readouterr().out) == {
        "projects": [],
        "limit_reached": False,
    }


async def test_catalog_failure_does_not_follow_redirect():
    calls = []

    def respond(request):
        calls.append(request)
        return httpx.Response(302, headers={"location": "https://other.invalid"})

    with pytest.raises(httpx.HTTPStatusError):
        await cli.list_projects(httpx.MockTransport(respond))
    assert len(calls) == 1
