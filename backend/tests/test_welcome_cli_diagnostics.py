"""Storage-error diagnostics on stderr name the failure class, never its content."""

from contextlib import asynccontextmanager

from pydantic import BaseModel, ValidationError
from sqlalchemy.exc import SQLAlchemyError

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
