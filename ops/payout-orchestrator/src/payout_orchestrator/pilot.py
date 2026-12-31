"""One manual USDT pilot payout: prepare, verify, sign, dispatch and reconcile in one run.

The person approves the terms beforehand; nothing here approves anything.
Only the settlement verdict words decide; no wallet, amount, bytes or error text is printed.
"""

import json
import os
import re
import stat
import sys
import time
import uuid
from collections.abc import Callable
from pathlib import Path
from typing import Protocol

from .config import ConfigError, PilotConfig, load_pilot_config
from .executor import DockerExecutor, ExecutorError
from .tick import exclusive

SETTLEMENT = "reward_settlement"
NEW_ATTEMPT = ("absent", "failed", "expired")
FINAL = ("settled", "failed")
COPIED = ("reservation", "binding", "request", "evidence")
UNIT_DONE = {"verify": (0,), "sign": (0, 10)}
UNIT_REFUSAL = {"verify": "verification_failed", "sign": "signing_failed"}
RAW_UNITS = re.compile(r"[1-9][0-9]{0,19}")
# These answers of `prepare` can follow a committed attempt.
UNKNOWN_PREPARE = ("storage_error", "internal_error", "ledger_unavailable")
# The backend claims within 10 s and resends for up to 90 s; 50 s for CLI start and a last RPC call.
DISPATCH_TIMEOUT_SECONDS = 10 + 90 + 50


class PilotExecutor(Protocol):
    def cli(
        self, module: str, args: list[str], stdin: str = "", timeout: int | None = None
    ) -> dict: ...

    def mkdir(self, container_path: str) -> None: ...

    def fetch(self, container_path: str, host_path: Path) -> None: ...

    def put(self, host_path: Path, container_path: str) -> None: ...

    def run_unit(self, unit: str) -> int: ...

    def stop_unit(self, unit: str) -> bool: ...

    def reset_unit(self, unit: str) -> bool: ...

    def remove_dir(self, container_path: str) -> None: ...


class Refused(Exception):
    """A step before `dispatch` said no; the only argument is a fixed verdict word."""


def _emit(verdict: str, step: str) -> int:
    sys.stdout.write(json.dumps({"verdict": verdict, "step": step}) + "\n")
    return 0 if verdict == "settled" else 1


def _alert(reason: str, verdict: str) -> None:
    sys.stderr.write(json.dumps({"alert": reason, "verdict": verdict}) + "\n")


def report_dispatch(answer: str) -> None:
    """An uncertain submission needs reconciliation, never another blind send."""
    if answer != "submitted":
        _alert("dispatch_unconfirmed", answer)


def _valid(quote: str, expected: str) -> bool:
    try:
        canonical = str(uuid.UUID(quote)) == quote
    except ValueError:
        return False
    return canonical and bool(RAW_UNITS.fullmatch(expected)) and int(expected) < 2**64


def _private(path: Path, mode: int) -> bool:
    try:
        info = os.lstat(path)
    except OSError:
        return False
    owned = stat.S_ISDIR(info.st_mode) and info.st_uid == os.geteuid()
    return owned and stat.S_IMODE(info.st_mode) == mode


class Pilot:
    """One run. It holds the step reached and the fresh names of this run's files."""

    def __init__(
        self,
        config: PilotConfig,
        executor: PilotExecutor,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self.cfg = config
        self.ex = executor
        self.clock = clock
        self.sleep = sleep
        self.step = "start"
        self.prepare_known = False

    def run(self, quote: str, expected: str) -> int:
        if not _valid(quote, expected):
            return _emit("invalid_input", self.step)
        if not (_private(self.cfg.input_dir, 0o2750) and _private(self.cfg.output_dir, 0o2770)):
            return _emit("unsafe_directory", self.step)
        if self.cfg.pause_path.exists():
            return _emit("paused", self.step)
        os.umask(0o027)  # the two unit users read the input files through their group
        try:
            with exclusive(self.cfg.lock_path) as owned:
                verdict = self._locked(quote, expected) if owned else "busy"
        except (ExecutorError, OSError):
            verdict = "step_failed"
        return _emit(verdict, self.step)

    def _settlement(
        self, command: str, body: dict, *directory: str, timeout: int | None = None
    ) -> str:
        args = [command, *directory]
        return self.ex.cli(SETTLEMENT, args, json.dumps(body), timeout)["verdict"]

    def _clear_old_units(self) -> None:
        # INVARIANT(usdt-pilot): a killed run leaves its sign instance loaded with a copy of
        # the key. Only the lock holder may do this; a failure never blocks `reconcile`.
        for kind in UNIT_DONE:
            pattern = f"payout-usdt-{kind}@*.service"
            stopped = self.ex.stop_unit(pattern)
            if not (self.ex.reset_unit(pattern) and stopped):
                _alert("unit_cleanup_failed", kind)

    def _discard(self, directory: str) -> None:
        try:
            self.ex.remove_dir(directory)
        except ExecutorError:
            _alert("cleanup_failed", self.step)

    def _locked(self, quote: str, expected: str) -> str:
        # INVARIANT(usdt-pilot): a new attempt opens only when the backend shows none open.
        self._clear_old_units()
        self.step = "check"
        state = self._settlement("reconcile", {"quote_id": quote})
        if state == "settled":
            return state
        if state not in NEW_ATTEMPT:
            self.step = "expire"
            state = self._settlement("expire", {"quote_id": quote, "expected_usdt_raw": expected})
            if state != "expired":
                return state
        return self._attempt(quote, expected)

    def _attempt(self, quote: str, expected: str) -> str:
        token = uuid.uuid4().hex
        directory = f"{self.cfg.container_request_dir}/usdt-{token}"
        instance = f"{quote}.{token}"
        self.step = "prepare"
        self.ex.mkdir(directory)  # outside the revoking block: nothing is open yet
        try:
            self._sign(quote, expected, directory, instance)
        except Refused as refusal:
            return self._revoked(directory, str(refusal))
        except Exception:  # noqa: BLE001 (nothing was sent yet; any failure must revoke)
            return self._revoked(directory, "step_failed")
        # INVARIANT(usdt-pilot): from here the bytes may be on the chain. Never revoke and
        # never prepare again in this run; only `reconcile` says what happened.
        self.step = "dispatch"
        try:
            body = {"expected_usdt_raw": expected}
            answer = self._settlement("dispatch", body, directory, timeout=DISPATCH_TIMEOUT_SECONDS)
        except Exception:  # noqa: BLE001 (a lost reply can follow a sent transaction)
            answer = "step_failed"
        report_dispatch(answer)
        state = self._reconciled(quote)
        if state in FINAL:
            self._discard(directory)
        return state

    def _sign(self, quote: str, expected: str, directory: str, instance: str) -> None:
        body = {"quote_id": quote, "worker_id": self.cfg.worker_id, "expected_usdt_raw": expected}
        verdict = self._settlement("prepare", body, directory)
        self.prepare_known = verdict not in UNKNOWN_PREPARE
        if verdict != "ready":
            raise Refused(verdict)
        self.step = "copy"
        for name in COPIED:
            target = self.cfg.input_dir / f"{instance}.{name}.json"
            self.ex.fetch(f"{directory}/{name}.json", target)
        self._unit("verify", instance)
        self._unpaused("sign")
        self._unit("sign", instance)
        self.step = "envelope"
        signed = self.cfg.output_dir / f"{instance}.signed.json"
        self.ex.put(signed, f"{directory}/envelope.json")
        self._unpaused("dispatch")

    def _unpaused(self, step: str) -> None:
        if self.cfg.pause_path.exists():
            self.step = step
            raise Refused("paused")

    def _unit(self, kind: str, instance: str) -> None:
        self.step = kind
        unit = f"payout-usdt-{kind}@{instance}.service"
        try:
            status = self.ex.run_unit(unit)
        finally:
            # A finished instance keeps its credential copy until it is stopped.
            if not self.ex.stop_unit(unit):
                _alert("unit_stop_failed", kind)
        if status not in UNIT_DONE[kind]:
            raise Refused(UNIT_REFUSAL[kind])

    def _revoked(self, directory: str, reason: str) -> str:
        try:
            answer = self._settlement("revoke", {}, directory)
        except ExecutorError:
            answer = "step_failed"
        if answer == "revoked":
            self._discard(directory)
        # `prepare` commits the attempt before it writes request.json, so `no_request` proves
        # nothing open only when the outcome of `prepare` is known.
        elif answer != "no_request" or not self.prepare_known:
            _alert("revoke_failed", answer)
        return reason

    def _reconciled(self, quote: str) -> str:
        self.step = "reconcile"
        deadline = self.clock() + self.cfg.reconcile_wait_seconds
        while True:
            try:
                state = self._settlement("reconcile", {"quote_id": quote})
            except ExecutorError:
                state = "step_failed"
            if state in FINAL or self.clock() >= deadline:
                return state
            self.sleep(self.cfg.reconcile_interval_seconds)


def main(args: list[str]) -> int:
    if len(args) != 3:
        sys.stderr.write("usage: payout-orchestrator pilot CONFIG QUOTE_ID EXPECTED_USDT_RAW\n")
        return 2
    try:
        config = load_pilot_config(Path(args[0]))
    except (ConfigError, OSError, ValueError, TypeError):
        return _emit("config_error", "start")
    executor = DockerExecutor(
        config.container, config.step_timeout_seconds, config.container_python
    )
    return Pilot(config, executor).run(args[1], args[2])
