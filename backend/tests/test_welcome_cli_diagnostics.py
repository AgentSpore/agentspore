"""Storage-error diagnostics on stderr name the failure class, never its content."""

from contextlib import asynccontextmanager
from datetime import UTC, datetime
from uuid import uuid4

from pydantic import BaseModel, ValidationError
from sqlalchemy.exc import DBAPIError, SQLAlchemyError

from app.cli import welcome_reward_decisions as cli

MARKER = "secret-marker@example.com"


class Payload(BaseModel):
    count: int


def factory(session=object()):
    @asynccontextmanager
    async def make():
        yield session

    return make


def validation_error() -> ValidationError:
    try:
        Payload(count=MARKER)
    except ValidationError as error:
        return error
    raise AssertionError("model accepted the marker")


async def failing_with(error: BaseException):
    async def work(_db):
        raise error

    return await cli.in_session(factory(), work)


async def test_validation_error_reports_class_loc_and_type_without_input(capsys):
    result = await failing_with(validation_error())

    captured = capsys.readouterr()
    assert result == {"verdict": "storage_error"}
    assert captured.out == ""
    assert "ValidationError" in captured.err
    assert "count" in captured.err
    assert "int_parsing" in captured.err
    assert MARKER not in captured.err


async def test_sqlalchemy_error_reports_class_and_cause_without_message(capsys):
    error = SQLAlchemyError(f"insert failed for {MARKER}")
    error.__cause__ = ConnectionResetError(MARKER)

    result = await failing_with(error)

    captured = capsys.readouterr()
    assert result == {"verdict": "storage_error"}
    assert "SQLAlchemyError" in captured.err
    assert "ConnectionResetError" in captured.err
    assert MARKER not in captured.err


async def test_shared_engine_reports_the_same_diagnostic(capsys):
    async def work(_factory):
        raise validation_error()

    failed = {"verdict": "storage_error", "approved": 0}
    result = await cli.shared_engine(factory(), work, failed)

    captured = capsys.readouterr()
    assert result == failed
    assert "ValidationError" in captured.err
    assert MARKER not in captured.err


class DriverTimeoutError(Exception):
    sqlstate = "55P03"


def two_level_chain() -> SQLAlchemyError:
    driver = DriverTimeoutError(MARKER)
    middle = RuntimeError(MARKER)
    middle.__cause__ = driver
    error = SQLAlchemyError(MARKER)
    error.__cause__ = middle
    return error


async def test_busy_verdict_prefixes_the_line_with_busy(capsys):
    result = await failing_with(two_level_chain())

    captured = capsys.readouterr()
    assert result == {"verdict": "busy"}
    assert captured.err.startswith("busy:")
    assert MARKER not in captured.err


async def test_root_cause_class_of_a_two_level_chain_is_reported(capsys):
    await failing_with(two_level_chain())

    assert "cause=DriverTimeoutError" in capsys.readouterr().err


async def test_model_validator_error_renders_empty_loc_as_model(capsys):
    stamp = datetime(2026, 1, 1, tzinfo=UTC)
    try:
        cli.WelcomeRewardDecision(
            grant_id=uuid4(),
            owner_user_id=uuid4(),
            source_event=uuid4(),
            policy_version=MARKER,
            outcome="deny",
            beneficiary_key=None,
            authority_ref="auth",
            evidence_ref="evidence",
            expected_revision=0,
            email_proof_at=None,
            issued_at=stamp,
            expires_at=stamp,
        )
    except ValidationError as error:
        failure = error
    else:
        raise AssertionError("model accepted an inverted interval")

    await failing_with(failure)

    err = capsys.readouterr().err
    assert err.strip() == "storage_error: ValidationError model:value_error"
    assert MARKER not in err


async def test_dispose_failure_is_reported(capsys, monkeypatch):
    class Engine:
        async def dispose(self):
            raise OSError(MARKER)

    monkeypatch.setattr(cli, "get_settings", lambda: type("S", (), {"database_url": "x"})())
    monkeypatch.setattr(cli, "create_async_engine", lambda *a, **k: Engine())

    async def work(_db):
        return {"verdict": "recorded"}

    class Session:
        async def __aenter__(self):
            return object()

        async def __aexit__(self, *exc):
            return False

    monkeypatch.setattr(cli, "async_sessionmaker", lambda *a, **k: Session)
    result = await cli.in_session(None, work)

    err = capsys.readouterr().err
    assert result == {"verdict": "storage_error"}
    assert err.startswith("storage_error: OSError")
    assert MARKER not in err


async def test_shared_engine_dispose_failure_is_reported(capsys, monkeypatch):
    class Engine:
        async def dispose(self):
            raise OSError(MARKER)

    monkeypatch.setattr(cli, "get_settings", lambda: type("S", (), {"database_url": "x"})())
    monkeypatch.setattr(cli, "create_async_engine", lambda *a, **k: Engine())
    monkeypatch.setattr(cli, "async_sessionmaker", lambda *a, **k: object())

    async def work(_factory):
        return {"verdict": "approved_clean", "approved": 1}

    result = await cli.shared_engine(None, work, {"verdict": "storage_error", "approved": 0})

    err = capsys.readouterr().err
    assert result == {"verdict": "storage_error", "approved": 1}
    assert err.startswith("storage_error: OSError")
    assert MARKER not in err


async def test_root_cause_follows_the_dbapi_orig_hop(capsys):
    adapter = RuntimeError(MARKER)
    adapter.__cause__ = DriverTimeoutError(MARKER)
    error = DBAPIError(f"select {MARKER}", {"email": MARKER}, adapter)

    result = await failing_with(error)

    err = capsys.readouterr().err
    assert result == {"verdict": "busy"}
    assert err.startswith("busy: DBAPIError cause=DriverTimeoutError")
    assert MARKER not in err
