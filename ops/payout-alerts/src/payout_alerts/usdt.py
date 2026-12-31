"""Private USDT pilot alerts. systemd retries from the last successful delivery."""

import http.client
import json
import os
import re
import subprocess  # noqa: S404 (fixed journalctl command, no shell)
from collections.abc import Iterable
from pathlib import Path

from .journal import command, next_item, seed_cursor
from .parse import UNIT_FAILED_ID
from .relay import read_cursor
from .wallet import PrivateWallet, deliver

CHECK = "payout-usdt-check.service"
ORCHESTRATOR = "payout-usdt-orchestrator.service"
ALERTS = {
    "dispatch_unconfirmed": "Отправка не подтверждена. Сверьте операцию до повтора.",
    "unit_cleanup_failed": "Не удалось очистить состояние службы.",
    "cleanup_failed": "Не удалось удалить временные данные.",
    "unit_stop_failed": "Не удалось остановить службу.",
    "revoke_failed": "Не удалось подтвердить отзыв разрешения.",
}
FAILURES = {
    CHECK: "Сбой учебной проверки.",
    ORCHESTRATOR: "Сбой службы управления выплатами.",
    "sign": "Сбой службы подписи.",
    "verify": "Сбой службы проверки.",
}


def failure(entry: dict) -> str | None:
    unit = entry.get("UNIT")
    if entry.get("_PID") != "1" or entry.get("_UID") != "0" or not isinstance(unit, str):
        return None
    if unit in (CHECK, ORCHESTRATOR):
        return FAILURES[unit]
    match = re.fullmatch(r"payout-usdt-(sign|verify)@[^/\s]+\.service", unit)
    return FAILURES[match[1]] if match else None


def incident(entry: dict) -> str | None:
    """Never interpolate journal data into messages, including instance names."""
    if entry.get("MESSAGE_ID") == UNIT_FAILED_ID:
        return failure(entry)
    source = entry.get("_SYSTEMD_UNIT")
    raw = entry.get("MESSAGE")
    if source not in (CHECK, ORCHESTRATOR) or not isinstance(raw, str):
        return None
    try:
        event = json.loads(raw)
    except (ValueError, RecursionError):
        return None
    if source == CHECK and event == {"alert": "usdt_check", "verdict": "no_funds"}:
        return "Учебная проверка уведомлений. Средства не перемещались."
    if source == ORCHESTRATOR and isinstance(event, dict):
        reason = event.get("alert")
        if isinstance(reason, str):
            return ALERTS.get(reason)
    return None


def consume(lines: Iterable[str], cursor: Path, target: PrivateWallet) -> None:
    quiet = 0
    for line in lines:
        entry = json.loads(line)
        position = entry.get("__CURSOR")
        if not isinstance(position, str) or not position:
            raise ValueError("Missing journal cursor")
        item, quiet = next_item(position, incident(entry), quiet)
        if item:
            deliver(cursor, target, item)


def main() -> int:
    try:
        target = PrivateWallet(os.environ["REGISTRATION_CHAT_ID"], os.environ["WALLET_USERNAME"])
        cursor = Path(os.environ["STATE_DIRECTORY"]) / "cursor"
        seed_cursor(cursor, subprocess.run)
        position = read_cursor(cursor)
        if not position:
            raise ValueError("Journal unavailable")
        args = [
            *command(position),
            "--no-tail",
            "--output-fields=MESSAGE,_SYSTEMD_UNIT,_PID,_UID,MESSAGE_ID,UNIT",
        ]
        with subprocess.Popen(args, stdout=subprocess.PIPE, text=True) as proc:  # noqa: S603 (fixed argv)
            try:
                consume(proc.stdout or (), cursor, target)
            finally:
                proc.terminate()
    except (ValueError, KeyError, OSError, http.client.HTTPException, subprocess.SubprocessError):
        # Never log transport errors containing bot URLs or journal content.
        print("Private USDT relay interrupted. Retrying from saved cursor.")
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
