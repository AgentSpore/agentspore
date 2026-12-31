import json

import pytest

from payout_alerts.parse import UNIT_FAILED_ID
from payout_alerts.usdt import consume
from payout_alerts.wallet import PrivateWallet

PRIVATE = {"type": "private", "id": 123, "username": "Owner"}
CHECK = "payout-usdt-check.service"
ORCH = "payout-usdt-orchestrator.service"


def line(unit=CHECK, reason="usdt_check", verdict="no_funds", **extra):
    return json.dumps(
        {
            "__CURSOR": "new",
            "_SYSTEMD_UNIT": unit,
            "MESSAGE": json.dumps({"alert": reason, "verdict": verdict}),
            **extra,
        }
    )


def test_only_safe_text_and_trusted_units(tmp_path):
    calls = []

    def request(method, fields):
        calls.append((method, fields))
        return PRIVATE if method == "getChat" else {"chat": PRIVATE}

    cursor = tmp_path / "cursor"
    failed = {"MESSAGE_ID": UNIT_FAILED_ID, "_UID": "0", "_PID": "1"}
    consume(
        [
            line("other.service"),
            line(verdict="unknown"),
            line(ORCH),
            line(UNIT="payout-usdt-sign@secret.service", **{**failed, "_PID": "2"}, unit="other"),
            line(UNIT="payout-usdt-sign@.service", **failed, unit="other"),
            line(),
            line(ORCH, "dispatch_unconfirmed", "secret"),
            line(UNIT="payout-usdt-sign@secret.service", **failed, unit="init.scope"),
            line(UNIT="payout-usdt-verify@secret.service", **failed, unit="init.scope"),
        ],
        cursor,
        PrivateWallet("123", "owner", request),
    )
    assert [name for name, _ in calls] == ["getChat", "sendMessage"] * 4
    assert "secret" not in repr(calls)
    assert "USDT" in calls[1][1]["text"]
    assert cursor.read_text() == "new"


@pytest.mark.parametrize("change", [{"username": "other"}, {"id": 124}, {"type": "group"}])
def test_recipient_changed(tmp_path, change):
    def request(method, fields):
        assert method == "getChat"
        return PRIVATE | change

    cursor = tmp_path / "cursor"
    with pytest.raises(ValueError):
        consume([line()], cursor, PrivateWallet("123", "owner", request))
    assert not cursor.exists()


def test_failed_send_replays_from_last_success(tmp_path):
    cursor = tmp_path / "cursor"

    def request(method, fields):
        if method == "getChat":
            return PRIVATE
        if cursor.exists():
            raise TimeoutError
        return {"chat": PRIVATE}

    with pytest.raises(TimeoutError):
        consume([line(__CURSOR="first"), line()], cursor, PrivateWallet("123", "owner", request))
    assert cursor.read_text() == "first"
