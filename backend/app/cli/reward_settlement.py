"""Operator commands of the private USDT pilot. One JSON object in, one verdict out."""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import stat
import sys
from typing import TextIO, cast
from uuid import UUID

import httpx
from loguru import logger
from pydantic import BaseModel, ConfigDict
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.cli.payout_bootstrap import storage
from app.cli.reward_accounting import CONFIG_ERRORS, STORAGE_ERRORS

try:
    from app.core.config import get_settings
    from app.schemas.payout_delivery import NetworkConfig, SignedEnvelope, SigningRequest
    from app.schemas.solana_choice import PositiveUnits
    from app.services.payout_delivery_service import RECEIPT_ERRORS
    from app.services.payout_network_config import ConfigurationError, load_network_config
    from app.services.reward_attempt_service import RewardAttemptService, request_digest
    from app.services.reward_settlement_service import RewardSettlementService
except CONFIG_ERRORS:
    IMPORT_READY = False
else:
    IMPORT_READY = True

    class Empty(BaseModel):
        model_config = ConfigDict(strict=True, frozen=True, extra="forbid")

    class Quote(Empty):
        quote_id: UUID

    class Funded(Empty):
        expected_usdt_raw: PositiveUnits

    class Expiry(Quote, Funded):
        pass

    INPUTS = {
        "dispatch": Funded,
        "revoke": Empty,
        "reconcile": Quote,
        "expire": Expiry,
    }

MAX_BYTES = 8192
# The only verdict of each command that exits 0.
SUCCESS = {
    "dispatch": "submitted",
    "revoke": "revoked",
    "reconcile": "settled",
    "expire": "expired",
}
NO_DIRECTORY = {"reconcile", "expire"}


class PrivateDirectory:
    """A directory only this user can touch. Every file is opened relative to it."""

    def __init__(self, path: str) -> None:
        if not os.path.isabs(path) or os.path.realpath(path) != path:
            raise ValueError
        self.fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        info = os.fstat(self.fd)
        if info.st_uid != os.geteuid() or stat.S_IMODE(info.st_mode) != 0o700:
            os.close(self.fd)
            raise ValueError

    def read(self, name: str) -> bytes | None:
        """The bytes of a bounded regular file, or None when there is no such file."""
        try:
            fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=self.fd)
        except FileNotFoundError:
            return None
        with os.fdopen(fd, "rb") as handle:
            data = handle.read(MAX_BYTES + 1)
            if not stat.S_ISREG(os.fstat(fd).st_mode) or len(data) > MAX_BYTES:
                raise ValueError
        return data


class Operator:
    """One command each. Every method returns the verdict word."""

    def __init__(
        self,
        sessions: async_sessionmaker[AsyncSession],
        client: httpx.Client,
        config: NetworkConfig,
        directory: PrivateDirectory | None,
    ) -> None:
        self.sessions = sessions
        # None only for the commands that take no DIR and never touch it.
        self.directory = cast(PrivateDirectory, directory)
        self.attempts = RewardAttemptService(sessions, client, config)
        self.settlement = RewardSettlementService(sessions, client, config)

    def request(self) -> tuple[SigningRequest, str] | str:
        """The stored request with the digest of its file, or why there is none."""
        try:
            raw = self.directory.read("request.json")
            if raw is None:
                return "no_request"
            return SigningRequest.model_validate_json(raw), hashlib.sha256(raw).hexdigest()
        except (OSError, ValueError):
            return "invalid_request"

    async def dispatch(self, data: Funded) -> str:
        stored = self.request()
        if isinstance(stored, str):
            return stored
        try:
            signed = self.directory.read("envelope.json") or b""
            envelope = SignedEnvelope.model_validate_json(signed)
        except (OSError, ValueError):
            return "invalid_envelope"
        expected = int(data.expected_usdt_raw)
        verdict = await self.settlement.dispatch(stored[0], envelope, expected)
        # INVARIANT(usdt-pilot): a ledger failure can follow a committed claim.
        return "reconcile_required" if verdict == "ledger_unavailable" else verdict

    async def revoke(self, data: Empty) -> str:
        stored = self.request()
        if isinstance(stored, str):
            return stored
        request = stored[0]
        digest = request_digest(request)
        return await self.attempts.revoke(request.intent_id, request.epoch, digest)

    async def reconcile(self, data: Quote) -> str:
        return await self.settlement.reconcile(data.quote_id)

    async def expire(self, data: Expiry) -> str:
        return await self.attempts.expire(data.quote_id, int(data.expected_usdt_raw))


def _unique(items: list[tuple[str, object]]) -> dict:
    obj = dict(items)
    if len(obj) != len(items):
        raise ValueError
    return obj


def _emit(out: TextIO, command: str, verdict: str) -> int:
    out.write(json.dumps({"verdict": verdict}) + "\n")
    return 0 if verdict == SUCCESS.get(command) else 1


def _parse(args: list[str], raw: bytes) -> Empty:
    command = args[0] if args else ""
    if command not in INPUTS or len(args) != (1 if command in NO_DIRECTORY else 2):
        raise ValueError
    if len(raw) > MAX_BYTES or not isinstance(json.loads(raw, object_pairs_hook=_unique), dict):
        raise ValueError
    return INPUTS[command].model_validate_json(raw)


def _prepared(args: list[str], raw: bytes) -> tuple | str:
    """The input, settings and network of a command, or the verdict that stops it."""
    if not IMPORT_READY:
        return "configuration_error"
    try:
        data = _parse(args, raw)
    except (ValueError, RecursionError):
        return "invalid_input"
    try:
        settings = get_settings()
        # Switching the pilot off must not stop revocation or reconciliation.
        if args[0] == "dispatch" and not settings.reward_usdt_dispatch_enabled:
            return "disabled"
        return data, settings, load_network_config(settings.reward_usdt_network_config_path)
    except (ConfigurationError, *CONFIG_ERRORS):
        return "configuration_error"


async def run(
    args: list[str],
    raw: bytes,
    out: TextIO,
    *,
    session_factory: async_sessionmaker[AsyncSession] | None = None,
    transport: httpx.BaseTransport | None = None,
) -> int:
    command = args[0] if args else ""
    prepared = _prepared(args, raw)
    if isinstance(prepared, str):
        return _emit(out, command, prepared)
    data, settings, config = prepared
    try:
        directory = PrivateDirectory(args[1]) if len(args) == 2 else None
    except (OSError, ValueError):
        return _emit(out, command, "unsafe_directory")
    try:
        async with storage(settings, session_factory) as sessions:
            with httpx.Client(timeout=5, trust_env=False, transport=transport) as client:
                operator = Operator(sessions, client, config, directory)
                verdict = await getattr(operator, command)(data)
    except (*STORAGE_ERRORS, *RECEIPT_ERRORS) as exc:
        # The text can carry a URL or SQL parameters. A dispatch may already be claimed.
        logger.error("USDT command stopped: {} {}", command, type(exc).__name__)
        stopped = "storage_error" if isinstance(exc, STORAGE_ERRORS) else "internal_error"
        verdict = "reconcile_required" if command == "dispatch" else stopped
    finally:
        if directory is not None:
            os.close(directory.fd)
    return _emit(out, command, verdict)


def main(args: list[str]) -> int:
    return asyncio.run(run(args, sys.stdin.buffer.read(MAX_BYTES + 1), sys.stdout))


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
