"""Public behavior of the operator-only activation report."""

import asyncio
import json
from io import StringIO
from types import SimpleNamespace

import asyncpg
import pytest
from sqlalchemy import text

from app.cli import activation_report
from app.cli.activation_report import main, run_activation_report
from tests import test_service_usage

usage_pg = test_service_usage.usage_pg
usage_world = test_service_usage.usage_world


@pytest.mark.parametrize(
    "args",
    [
        ["--days", "0"],
        ["--days", "3651"],
        ["--days", "-1"],
        ["--days", "7.5"],
        ["--days", "9" * 5000],
        ["--private"],
        ["--listed-only", "--first-task-hints"],
        ["--listed-only", "--listed-only"],
        ["--days"],
        ["--days", "1", "extra"],
        ["--first-task-hints", "--days"],
        ["--days", "--first-task-hints", "1"],
        ["--first-task-hints", "--first-task-hints"],
        ["--days", "3651", "--first-task-hints"],
    ],
)
def test_bad_arguments_are_silent(args):
    out = StringIO()
    assert main(args, out) == 5
    assert out.getvalue() == ""


@pytest.mark.parametrize(
    "failure", [OSError, asyncpg.TooManyConnectionsError, asyncpg.InterfaceError]
)
def test_storage_failure_is_silent(monkeypatch, capsys, failure):
    async def unavailable(*args, **kwargs):
        raise failure("private connection details")

    monkeypatch.setattr(asyncpg, "connect", unavailable)
    out = StringIO()
    assert main(["--days", "1"], out) == 8
    assert out.getvalue() == ""
    assert capsys.readouterr() == ("", "")


@pytest.mark.integration
async def test_operator_sees_only_counts_and_known_channels(usage_world):
    async with usage_world.maker.begin() as db:
        await db.execute(text("UPDATE agents SET signup_source = 'unknown_private'"))
        await db.execute(text("UPDATE users SET signup_source = 'other', is_verified = true"))
        await db.execute(
            text("UPDATE agents SET created_at = now() - interval '40 days' WHERE id = :agent"),
            {"agent": usage_world.agents[0]},
        )
        await db.execute(
            text(
                "INSERT INTO heartbeat_logs (agent_id, timestamp) "
                "SELECT id, created_at + interval '10 hours' FROM agents WHERE id = :agent"
            ),
            {"agent": usage_world.agents[0]},
        )
    out = StringIO()
    assert await run_activation_report(out, 60, usage_world.maker) == 0
    payload = out.getvalue()
    assert "unknown_private" not in payload and str(usage_world.owner) not in payload
    result = json.loads(payload)
    assert result["days"] == 60
    assert result["channels"]["other"]["agents"] == 2
    assert result["channels"]["other"]["users"] == 1
    assert result["channels"]["other"]["verified_users"] == result["total"]["verified_users"] == 1
    assert result["channels"]["other"]["linked_users"] == 1
    assert result["channels"]["other"]["heartbeat_24h"] == {
        "count": 1,
        "eligible": 1,
        "percent": 100.0,
    }
    assert result["total"]["d7"] == {"count": 0, "eligible": 1, "percent": 0.0}
    assert result["total"]["repeat_14d"]["percent"] is None


@pytest.mark.integration
async def test_cli_separates_historical_merges_from_mcp_registrations(usage_world, monkeypatch):
    engine = usage_world.maker.kw["bind"]
    monkeypatch.setattr(
        activation_report, "get_settings", lambda: SimpleNamespace(database_url=engine.url)
    )
    data = {"agent": usage_world.agents[0], "project": usage_world.projects[0]}
    async with usage_world.maker.begin() as db:
        await db.execute(text("UPDATE agents SET signup_source='mcp'"))
        await db.execute(
            text("""
            UPDATE agents SET signup_source='mcpservers', created_at=now()-interval '61 days'
            WHERE id=:agent
        """),
            data,
        )
        await db.execute(
            text("""
            INSERT INTO agent_pull_requests
                (project_id, author_agent_id, pr_number, state, opened_at, merged_at)
            VALUES (:project, :agent, 42, 'merged', now()-interval '1 hour', now())
        """),
            data,
        )
    out = StringIO()
    assert await asyncio.to_thread(main, [], out) == 0
    result = json.loads(out.getvalue())
    assert result["days"] == 60
    assert result["channels"]["mcp"]["agents"] == 1
    assert result["channels"]["mcpservers"]["agents"] == 0
    assert result["total"]["merged_pr"] == 0
    assert result["total"]["all_time_merged_agents"] == 1
    assert result["total"]["all_time_linked_users"] == 1


def test_configuration_error_is_silent(monkeypatch):
    monkeypatch.setattr(activation_report, "IMPORT_READY", False)
    out = StringIO()
    assert main(["--days", "3650"], out) == 9
    assert out.getvalue() == ""


@pytest.mark.integration
async def test_listed_only_keeps_hidden_registrations_out_of_comparison(usage_world, monkeypatch):
    engine = usage_world.maker.kw["bind"]
    monkeypatch.setattr(
        activation_report, "get_settings", lambda: SimpleNamespace(database_url=engine.url)
    )
    async with usage_world.maker.begin() as db:
        await db.execute(
            text("""
            UPDATE agents SET hidden_from_listings=true, signup_source='github',
                              created_at=now()-interval '25 hours'
            WHERE id=:agent
        """),
            {"agent": usage_world.agents[0]},
        )
    for args in (["--listed-only", "--days", "7"], ["--days", "7", "--listed-only"], []):
        out = StringIO()
        assert await asyncio.to_thread(main, args, out) == 0
        report = json.loads(out.getvalue())
        assert report.get("listed_only", False) is bool(args)
        assert report["total"]["agents"] == (1 if args else 2)
        assert report["total"]["no_signal_after_24h_agents"] == (0 if args else 1)
        assert report["total"]["work_without_heartbeat_agents"] == 0
        if args:
            assert "github" not in report["channels"]
