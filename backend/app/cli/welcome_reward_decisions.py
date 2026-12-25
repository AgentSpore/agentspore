"""Trusted operator decision writer: bounded stdin, rollback unless --apply."""

from __future__ import annotations

import asyncio
import functools
import json
import re
import sys
from collections.abc import Awaitable, Callable
from typing import Literal, TextIO
from uuid import UUID

from asyncpg import exceptions as pg_errors
from pydantic import ValidationError
from sqlalchemy.exc import ArgumentError, SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

STORAGE_ERRORS = (
    SQLAlchemyError,
    pg_errors.PostgresError,
    pg_errors.InterfaceError,
    pg_errors.InternalClientError,
    OSError,
    ValueError,
    RuntimeError,
    OverflowError,
)
LOCK_TIMEOUT_SQLSTATE = "55P03"
DEFAULT_MAX = 20
GRANT_REF = re.compile(
    r"[0-9a-f]{8}(?:-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})?", re.ASCII
)
# Model imports initialize database settings, and a settings ValidationError echoes env input.
# Only configuration failures (settings, default secret, malformed or unknown database URL)
# are masked; ImportError/TypeError from a code defect propagate as an ordinary traceback
# (code frames and symbol names, no environment values).
try:
    from app.core.config import Settings, get_settings
    from app.repositories.welcome_agent_reward_repo import WelcomeAgentRewardRepository
    from app.repositories.welcome_auto_decision_repo import WelcomeAutoDecisionRepository
    from app.repositories.welcome_review_repo import WelcomeReviewRepository
    from app.repositories.welcome_reward_repo import WelcomeRewardRepository
    from app.schemas.welcome_reward_decisions import (
        WelcomeRewardDecision,
        WelcomeRewardDecisionResult,
    )
    from app.services.welcome_agent_reward_service import WelcomeAgentRewardService
    from app.services.welcome_auto_decision_service import WelcomeAutoDecisionService
    from app.services.welcome_beneficiary_service import WelcomeBeneficiaryService
    from app.services.welcome_review_service import WelcomeReviewService, needs_operator
    from app.services.welcome_reward_decision_service import WelcomeRewardDecisionService
except (ValueError, OSError, RuntimeError, ArgumentError):
    IMPORT_READY = False
else:
    IMPORT_READY = True

EXIT_CODES = {
    "validated": 0,
    "recorded": 0,
    "replayed": 0,
    "invalid_input": 5,
    "not_found": 6,
    "conflict": 7,
    "storage_error": 8,
    "configuration_error": 9,
    "stale": 10,
    "busy": 11,
    "ineligible": 12,
    "assessed": 0,
    "auto_decided": 0,
    "disabled": 13,
    "approved_clean": 0,
    "ambiguous": 14,
}


def is_lock_timeout(error: BaseException | None) -> bool:
    """Detect lock_timeout through SQLAlchemy's driver wrappers by SQLSTATE."""
    seen: set[int] = set()
    while error is not None and id(error) not in seen:
        seen.add(id(error))
        if getattr(error, "sqlstate", None) == LOCK_TIMEOUT_SQLSTATE:
            return True
        error = getattr(error, "orig", None) or error.__cause__
    return False


def root_cause(error: BaseException) -> BaseException:
    """Follow driver wrappers (orig, then __cause__) to the innermost exception."""
    seen: set[int] = set()
    while id(error) not in seen:
        seen.add(id(error))
        inner = getattr(error, "orig", None) or error.__cause__
        if inner is None:
            break
        error = inner
    return error


def report_storage_error(error: BaseException, verdict: str) -> None:
    """Write one stderr line naming the failure; never its message, input, SQL or URL."""
    parts = [type(error).__name__]
    root = root_cause(error)
    if root is not error:
        parts.append(f"cause={type(root).__name__}")
    if isinstance(error, ValidationError):
        details = error.errors(include_input=False, include_url=False)
        parts.extend(
            f"{'.'.join(map(str, detail['loc'])) or 'model'}:{detail['type']}" for detail in details
        )
    print(f"{verdict}:", *parts, file=sys.stderr)


def unique_object(pairs: list[tuple[str, object]]) -> dict:
    """Reject ambiguous duplicate JSON keys before schema validation."""
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate_key")
        result[key] = value
    return result


async def in_session(
    session_factory: async_sessionmaker[AsyncSession] | None,
    work: Callable[[AsyncSession], Awaitable[dict]],
) -> dict:
    """Run work in one session; report only fixed verdicts, dispose the engine we created."""
    engine = None
    try:
        if session_factory is None:
            engine = create_async_engine(
                get_settings().database_url, echo=False, isolation_level="READ COMMITTED"
            )
            session_factory = async_sessionmaker(engine, expire_on_commit=False)
        async with session_factory() as db:
            output = await work(db)
    except STORAGE_ERRORS as error:
        verdict = "busy" if is_lock_timeout(error) else "storage_error"
        report_storage_error(error, verdict)
        output = {"verdict": verdict}
    finally:
        if engine is not None:
            try:
                await engine.dispose()
            except STORAGE_ERRORS as error:
                report_storage_error(error, "storage_error")
                output = {"verdict": "storage_error"}
    return output


async def execute(
    intent: WelcomeRewardDecision,
    apply: bool,
    session_factory: async_sessionmaker[AsyncSession] | None,
) -> dict:
    """Report success only after transaction completion and engine disposal."""

    async def record(db: AsyncSession) -> dict:
        service = WelcomeRewardDecisionService(WelcomeRewardRepository(db))
        return await conclude(db, await service.record(intent), service, apply)

    return await in_session(session_factory, record)


async def conclude(
    db: AsyncSession,
    result: WelcomeRewardDecisionResult,
    service: WelcomeRewardDecisionService,
    apply: bool,
) -> dict:
    """Commit and notify only an applied success; otherwise roll back. Return the fixed output."""
    written = apply and result.verdict in {"recorded", "replayed"}
    if written:
        await db.commit()
        await WelcomeRewardDecisionService.deliver(service.notices)
    else:
        await db.rollback()
    if not apply and result.verdict == "recorded":
        return {"verdict": "validated", "applied": False}
    return result.model_dump(exclude_none=True) | {"applied": written}


async def run_assess(
    user_id: str,
    destination: TextIO,
    session_factory: async_sessionmaker[AsyncSession] | None = None,
) -> int:
    """Print the canonical beneficiary key and hold codes; writes nothing, never prints email."""
    if not IMPORT_READY:
        output = {"verdict": "configuration_error"}
    else:
        try:
            owner = UUID(user_id)
        except ValueError:
            owner = None
        if owner is None:
            output = {"verdict": "invalid_input"}
        else:

            async def assess(db: AsyncSession) -> dict:
                now = await WelcomeRewardRepository(db).decision_clock()
                found = await WelcomeBeneficiaryService(WelcomeRewardRepository(db)).assess(
                    owner, now
                )
                await db.rollback()
                if found is None:
                    return {"verdict": "not_found"}
                return {"verdict": "assessed"} | found.model_dump(mode="json")

            output = await in_session(session_factory, assess)
    destination.write(json.dumps(output) + "\n")
    return EXIT_CODES[output["verdict"]]


def auto_service(db: AsyncSession, age: int, limit: int) -> WelcomeAutoDecisionService:
    """Bind the automatic rules to one session."""
    return WelcomeAutoDecisionService(
        WelcomeRewardRepository(db), WelcomeAutoDecisionRepository(db), age, limit
    )


async def approve_in_transaction(
    db: AsyncSession, application: dict, rules: tuple[int, int], apply: bool
) -> dict:
    """One approval per short transaction; dry-run rolls back each."""
    service = auto_service(db, *rules)
    outcome = await service.approve(application)
    if apply and outcome == "approved":
        await db.commit()
        await WelcomeRewardDecisionService.deliver(service.decisions.notices)
    else:
        await db.rollback()
    return {"outcome": outcome}


async def shared_engine(
    session_factory: async_sessionmaker[AsyncSession] | None,
    work: Callable[[async_sessionmaker[AsyncSession]], Awaitable[dict]],
    failed: dict,
) -> dict:
    """Run `work` on one engine (ours unless injected), disposed once; else `failed`."""
    engine = None
    output = failed
    try:
        if session_factory is None:
            engine = create_async_engine(
                get_settings().database_url, echo=False, isolation_level="READ COMMITTED"
            )
            session_factory = async_sessionmaker(engine, expire_on_commit=False)
        output = await work(session_factory)
    except STORAGE_ERRORS as error:
        report_storage_error(error, failed["verdict"])
        output = failed
    finally:
        if engine is not None:
            try:
                await engine.dispose()
            except STORAGE_ERRORS as error:
                report_storage_error(error, "storage_error")
                output = output | {"verdict": "storage_error"}
    return output


async def auto_decide(
    session_factory: async_sessionmaker[AsyncSession] | None, rules: tuple[int, int], apply: bool
) -> dict:
    """Share one engine across steps; report approvals made before a failure."""
    failed = {"verdict": "storage_error", "approved": 0, "applied": apply}
    return await shared_engine(
        session_factory, lambda factory: approve_all(factory, rules, apply), failed
    )


async def approve_all(
    session_factory: async_sessionmaker[AsyncSession], rules: tuple[int, int], apply: bool
) -> dict:
    """List candidates read-only, then approve them one transaction at a time."""

    async def listing(db: AsyncSession) -> dict:
        found = await auto_service(db, *rules).candidates()
        await db.rollback()
        return {"found": found}

    listed = await in_session(session_factory, listing)
    if "found" not in listed:
        return listed | {"approved": 0, "applied": apply}
    applications, total, remaining = listed["found"]
    approved = 0
    for application in applications:
        if approved >= remaining:
            break
        step = functools.partial(
            approve_in_transaction, application=application, rules=rules, apply=apply
        )
        result = await in_session(session_factory, step)
        if "outcome" not in result:
            return result | {"approved": approved, "applied": apply}
        if result["outcome"] == "capped":
            break
        approved += result["outcome"] == "approved"
    return {
        "verdict": "auto_decided",
        "approved": approved,
        "left": total - approved,
        "applied": apply,
    }


async def run_auto_decide(
    destination: TextIO,
    apply: bool = False,
    session_factory: async_sessionmaker[AsyncSession] | None = None,
    settings: Settings | None = None,
) -> int:
    """Approve rule-satisfying applications; disabled unless both limits are configured."""
    if not IMPORT_READY:
        output = {"verdict": "configuration_error"}
    else:
        settings = settings if settings is not None else get_settings()
        rules = (settings.welcome_auto_min_account_age_days, settings.welcome_auto_daily_limit)
        if min(rules) <= 0:
            output = {"verdict": "disabled"}
        else:
            output = await auto_decide(session_factory, rules, apply)
    destination.write(json.dumps(output) + "\n")
    return EXIT_CODES[output["verdict"]]


def review_service(db: AsyncSession) -> WelcomeReviewService:
    """Bind the review reads and the manual decision writer to one session."""
    return WelcomeReviewService(
        WelcomeRewardRepository(db),
        WelcomeReviewRepository(db),
        WelcomeAutoDecisionRepository(db),
        get_settings().welcome_auto_min_account_age_days,
    )


def agent_service(db: AsyncSession) -> WelcomeAgentRewardService:
    """Agent welcome reads and the operator decision writer on one session."""
    return WelcomeAgentRewardService(WelcomeAgentRewardRepository(db), WelcomeRewardRepository(db))


def render_agents(rows: list) -> str:
    """Open agent grants: status, handle, agent age and platform work."""
    lines = ["AGENT GRANT  STATUS    HANDLE                 AGE   COMMITS  PRS  LAST_HEARTBEAT"]
    for row in rows:
        beat = row.last_heartbeat.strftime("%Y-%m-%d %H:%M") if row.last_heartbeat else "-"
        lines.append(
            f"{str(row.grant_id)[:8]}     {row.status:<9} {row.handle[:21]:<22} "
            f"{age_text(row.age_seconds):<5} {row.commits:<8} {row.pull_requests:<4} {beat}"
        )
    waiting = sum(row.status == "waiting" for row in rows)
    counts = f"agent_waiting={waiting} agent_open={len(rows) - waiting}"
    return "\n".join([*lines, counts]) + "\n"


def age_text(seconds: int) -> str:
    """Compact age: minutes under two hours, hours under two days, else days."""
    if seconds < 7200:
        return f"{seconds // 60}m"
    return f"{seconds // 3600}h" if seconds < 172800 else f"{seconds // 86400}d"


def render_review(rows: list, total: int) -> str:
    """Fixed-column table plus a counter line; the address is masked, nothing else identifies."""
    lines = ["GRANT     AGE   EMAIL_DUP  WALLET_DUP  EMAIL                 HOLDS"]
    for row in rows:
        lines.append(
            f"{str(row.grant_id)[:8]}  {age_text(row.age_seconds):<5} "
            f"{'yes' if row.email_match else '-':<10} {'yes' if row.wallet_match else '-':<11} "
            f"{row.email_masked:<21} {','.join(row.holds) or ('expired' if row.expired else '-')}"
        )
    clean = sum(row.clean for row in rows)
    return "\n".join([*lines, f"pending={total} shown={len(rows)} clean={clean}"]) + "\n"


async def read_pending(session_factory: async_sessionmaker[AsyncSession] | None) -> dict:
    """Read-only snapshot: wallet-first applications with their holds, and the full count."""

    async def listing(db: AsyncSession) -> dict:
        service = review_service(db)
        found = {"rows": await service.rows(), "total": await service.total()}
        found["agents"] = await agent_service(db).review_rows()
        await db.rollback()
        return found

    return await in_session(session_factory, listing)


def finish(output: dict, destination: TextIO) -> int:
    """Write a fixed-verdict JSON line and map it to its exit code."""
    destination.write(json.dumps(output) + "\n")
    return EXIT_CODES[output["verdict"]]


async def run_review(
    destination: TextIO, session_factory: async_sessionmaker[AsyncSession] | None = None
) -> int:
    """Print the pending-application table; writes nothing."""
    if not IMPORT_READY:
        return finish({"verdict": "configuration_error"}, destination)
    found = await read_pending(session_factory)
    if "rows" not in found:
        return finish(found, destination)
    destination.write(render_review(found["rows"], found["total"]))
    if found["agents"]:
        destination.write(render_agents(found["agents"]))
    return 0


async def run_pending_signal(
    destination: TextIO, session_factory: async_sessionmaker[AsyncSession] | None = None
) -> int:
    """Print the counters-only alert line when an application needs the operator."""
    if not IMPORT_READY:
        return finish({"verdict": "configuration_error"}, destination)
    found = await read_pending(session_factory)
    if "rows" not in found:
        return finish(found, destination)
    waiting = [row for row in found["rows"] if needs_operator(row)]
    if waiting:
        clean = sum(row.clean for row in waiting)
        alert = {"alert": "welcome_pending", "pending": len(waiting), "clean": clean}
        destination.write(json.dumps(alert) + "\n")
    return 0


async def approve_clean_one(db: AsyncSession, grant_id: UUID, apply: bool) -> dict:
    """One approval per short transaction; a dry run rolls each back."""
    service = review_service(db)
    outcome = await service.approve(grant_id)
    if apply and outcome == "approved":
        await db.commit()
        await WelcomeRewardDecisionService.deliver(service.decisions.notices)
    else:
        await db.rollback()
    return {"outcome": outcome}


async def approve_clean_all(
    session_factory: async_sessionmaker[AsyncSession], apply: bool, limit: int | None
) -> dict:
    """List clean rows, then approve each in its own session; errors report approvals so far."""
    found = await read_pending(session_factory)
    if "rows" not in found:
        return found | {"approved": 0, "applied": apply}
    approved = 0
    for row in [row for row in found["rows"] if row.clean][:limit]:
        step = functools.partial(approve_clean_one, grant_id=row.grant_id, apply=apply)
        result = await in_session(session_factory, step)
        if "outcome" not in result:
            return result | {"approved": approved, "applied": apply}
        approved += result["outcome"] == "approved"
    output = {"verdict": "approved_clean", "approved": approved, "applied": apply}
    return output | {"left": found["total"] - approved}


async def run_approve_clean(
    destination: TextIO,
    apply: bool = False,
    limit: int | None = None,
    session_factory: async_sessionmaker[AsyncSession] | None = None,
) -> int:
    """Approve applications without holds or duplicate matches; dry run unless `apply`."""
    if not IMPORT_READY:
        return finish({"verdict": "configuration_error"}, destination)
    failed = {"verdict": "storage_error", "approved": 0, "applied": apply}
    output = await shared_engine(
        session_factory, lambda factory: approve_clean_all(factory, apply, limit), failed
    )
    return finish(output, destination)


async def deny_one(db: AsyncSession, prefix: str, apply: bool) -> dict:
    """One denial in one transaction; the intent is built and recorded before any rollback."""
    service = review_service(db)
    result = await service.deny(prefix)
    return await conclude(db, result, service.decisions, apply)


async def run_deny(
    destination: TextIO,
    grant: str,
    apply: bool = False,
    session_factory: async_sessionmaker[AsyncSession] | None = None,
) -> int:
    """Deny the one waiting application matching `grant`; dry run unless `apply`."""
    if not IMPORT_READY:
        return finish({"verdict": "configuration_error"}, destination)
    step = functools.partial(deny_one, prefix=grant, apply=apply)
    return finish(await in_session(session_factory, step), destination)


async def agent_decide_one(
    db: AsyncSession, outcome: Literal["allow", "deny"], prefix: str, apply: bool
) -> dict:
    """One agent decision in one transaction; a dry run rolls it back."""
    result = await agent_service(db).decide(prefix, outcome)
    written = apply and result.verdict == "recorded"
    await (db.commit() if written else db.rollback())
    if not apply and result.verdict == "recorded":
        return {"verdict": "validated", "applied": False}
    return result.model_dump(exclude_none=True) | {"applied": written}


async def run_agent_decision(
    destination: TextIO,
    outcome: Literal["allow", "deny"],
    prefix: str,
    apply: bool = False,
    session_factory: async_sessionmaker[AsyncSession] | None = None,
) -> int:
    """Allow or deny the one waiting agent application matching `prefix`; dry run unless `apply`."""
    if not IMPORT_READY:
        return finish({"verdict": "configuration_error"}, destination)
    step = functools.partial(agent_decide_one, outcome=outcome, prefix=prefix, apply=apply)
    return finish(await in_session(session_factory, step), destination)


async def run(
    source: TextIO,
    destination: TextIO,
    apply: bool = False,
    session_factory: async_sessionmaker[AsyncSession] | None = None,
) -> int:
    """Validate bounded JSON without exposing payloads or database error details."""
    if not IMPORT_READY:
        destination.write('{"verdict": "configuration_error"}\n')
        return EXIT_CODES["configuration_error"]
    try:
        payload = source.read(8193)
        if len(payload.encode("utf-8")) > 8192:
            raise ValueError("input_too_large")
        json.loads(payload, object_pairs_hook=unique_object)
        intent = WelcomeRewardDecision.model_validate_json(payload)
    except (ValueError, TypeError, OSError, RecursionError):
        output = {"verdict": "invalid_input"}
    else:
        output = await execute(intent, apply, session_factory)
    destination.write(json.dumps(output) + "\n")
    return EXIT_CODES[output["verdict"]]


def main_approve_clean(arguments: list[str], destination: TextIO) -> int:
    """Parse `[--max N] [--apply]`; N must be a positive integer, default DEFAULT_MAX."""
    apply = "--apply" in arguments
    rest = [a for a in arguments if a != "--apply"]
    limit = DEFAULT_MAX
    if rest[:1] == ["--max"] and len(rest) == 2 and rest[1].isdecimal() and int(rest[1]) > 0:
        limit, rest = int(rest[1]), []
    if rest or arguments.count("--apply") > 1:
        return finish({"verdict": "invalid_input"}, destination)
    return asyncio.run(run_approve_clean(destination, apply, limit))


def main_deny(arguments: list[str], destination: TextIO) -> int:
    """Parse `--grant <uuid or 8-hex prefix> [--apply]`; anything else is `invalid_input`."""
    rest = [a for a in arguments if a != "--apply"]
    valid = len(rest) == 2 and rest[0] == "--grant" and GRANT_REF.fullmatch(rest[1])
    if not valid or arguments.count("--apply") > 1:
        return finish({"verdict": "invalid_input"}, destination)
    return asyncio.run(run_deny(destination, rest[1], "--apply" in arguments))


def main_agent_decision(
    arguments: list[str], destination: TextIO, outcome: Literal["allow", "deny"]
) -> int:
    """Parse `--agent-grant <uuid or 8-hex prefix> [--apply]` for `approve` and `deny`."""
    rest = [a for a in arguments if a != "--apply"]
    valid = len(rest) == 2 and rest[0] == "--agent-grant" and GRANT_REF.fullmatch(rest[1])
    if not valid or arguments.count("--apply") > 1:
        return finish({"verdict": "invalid_input"}, destination)
    return asyncio.run(run_agent_decision(destination, outcome, rest[1], "--apply" in arguments))


def main_assess(arguments: list[str], destination: TextIO) -> int:
    """Parse `--user-id <uuid>` for `assess`."""
    if len(arguments) != 2 or arguments[0] != "--user-id":
        return finish({"verdict": "invalid_input"}, destination)
    return asyncio.run(run_assess(arguments[1], destination))


def main_auto_decide(arguments: list[str], destination: TextIO) -> int:
    """Parse `[--apply]` for `auto-decide`."""
    if arguments not in ([], ["--apply"]):
        return finish({"verdict": "invalid_input"}, destination)
    return asyncio.run(run_auto_decide(destination, apply=bool(arguments)))


def main_readonly(arguments: list[str], destination: TextIO, runner) -> int:
    """`review` and `pending-signal` take no arguments."""
    if arguments:
        return finish({"verdict": "invalid_input"}, destination)
    return asyncio.run(runner(destination))


def main(arguments: list[str], source: TextIO, destination: TextIO) -> int:
    """Accept `--apply`, `assess --user-id`, `auto-decide [--apply]`, `review`, `pending-signal`
    `approve-clean [--max N] [--apply]`, `deny --grant <id> [--apply]` or
    `approve|deny --agent-grant <id> [--apply]`; never echo others."""
    command, rest = arguments[:1], arguments[1:]
    routes = {
        "deny": lambda: (
            main_agent_decision(rest, destination, "deny")
            if rest[:1] == ["--agent-grant"]
            else main_deny(rest, destination)
        ),
        "approve": lambda: main_agent_decision(rest, destination, "allow"),
        "assess": lambda: main_assess(rest, destination),
        "auto-decide": lambda: main_auto_decide(rest, destination),
        "approve-clean": lambda: main_approve_clean(rest, destination),
        "review": lambda: main_readonly(rest, destination, run_review),
        "pending-signal": lambda: main_readonly(rest, destination, run_pending_signal),
    }
    if command and command[0] in routes:
        return routes[command[0]]()
    if arguments not in ([], ["--apply"]):
        return finish({"verdict": "invalid_input"}, destination)
    return asyncio.run(run(source, destination, apply=bool(arguments)))


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:], sys.stdin, sys.stdout))
