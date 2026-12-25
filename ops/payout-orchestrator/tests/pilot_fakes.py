"""Fake host for the pilot command: container files, both signer units and verdict words."""

import json
from pathlib import Path

from payout_orchestrator.executor import ExecutorError

QUOTE = "11111111-1111-4111-8111-111111111111"
WALLET = "WalletMustNeverBePrinted"
AMOUNT = "7340033"
WIRE = "SignedBytesMustNeverBePrinted"
PREPARED = ("reservation.json", "binding.json", "request.json", "evidence.json")


class FakeHost:
    """`script[name]` lists answers of one call; a ``BaseException`` entry is raised."""

    def __init__(self, input_dir: Path, output_dir: Path) -> None:
        self.input_dir = input_dir
        self.output_dir = output_dir
        self.script: dict[str, list] = {}
        self.calls: list[str] = []
        self.stopped: list[str] = []
        self.started: list[str] = []
        self.dirs: list[str] = []
        self.files: dict[str, bytes] = {}
        self.bodies: dict[str, list[dict]] = {}
        self.stop_ok = True
        self.hook = None
        self.timeouts: dict[str, int | None] = {}
        self.units: list[tuple[str, str]] = []
        self.removed: list[str] = []
        self.reset_ok = True

    def _answer(self, name: str, default):
        self.calls.append(name)
        if self.hook:
            self.hook(name)
        queue = self.script.get(name)
        answer = queue.pop(0) if queue else default
        if isinstance(answer, BaseException):
            raise answer
        return answer

    def cli(
        self, module: str, args: list[str], stdin: str = "", timeout: int | None = None
    ) -> dict:
        assert module == "reward_settlement"
        command = args[0]
        self.timeouts[command] = timeout
        self.bodies.setdefault(command, []).append(json.loads(stdin))
        defaults = {"prepare": "ready", "dispatch": "submitted", "revoke": "revoked"}
        defaults |= {"expire": "expired"}
        first = command == "reconcile" and "dispatch" not in self.calls
        verdict = self._answer(command, defaults.get(command, "absent" if first else "settled"))
        if command == "prepare" and verdict == "ready":
            for name in PREPARED:
                self.files[f"{args[1]}/{name}"] = f"{name} {WALLET} {AMOUNT}".encode()
        return {"verdict": verdict}

    def mkdir(self, container_path: str) -> None:
        self._answer("mkdir", None)
        self.dirs.append(container_path)

    def fetch(self, container_path: str, host_path: Path) -> None:
        self._answer("fetch", None)
        if container_path not in self.files:
            raise ExecutorError("fetch failed")
        host_path.write_bytes(self.files[container_path])

    def put(self, host_path: Path, container_path: str) -> None:
        self._answer("put", None)
        self.files[container_path] = host_path.read_bytes()

    def run_unit(self, unit: str) -> int:
        kind = "verify" if unit.startswith("payout-usdt-verify@") else "sign"
        status = self._answer(kind, 0)
        self.started.append(unit)
        instance = unit.split("@")[1].removesuffix(".service")
        if kind == "sign" and status in (0, 10):
            (self.output_dir / f"{instance}.signed.json").write_text(WIRE)
        return status

    def stop_unit(self, unit: str) -> bool:
        if "*" in unit:
            self.units.append(("stop", unit))
            return self.stop_ok
        self.calls.append("stop")
        self.stopped.append(unit)
        return self.stop_ok

    def reset_unit(self, unit: str) -> bool:
        self.units.append(("reset", unit))
        return self.reset_ok

    def remove_dir(self, container_path: str) -> None:
        self._answer("remove", None)
        self.removed.append(container_path)
