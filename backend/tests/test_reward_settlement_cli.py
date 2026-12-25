"""Operator commands of the private USDT pilot: send and close attempts, fixed verdicts."""

import base64
import io
import json
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import AsyncMock, Mock
from uuid import uuid4

import httpx
import pytest
import test_reward_settlement as base
from loguru import logger
from solders.hash import Hash
from solders.message import Message
from solders.signature import Signature
from solders.transaction import Transaction

from app.cli import reward_settlement as cli
from app.services.reward_attempt_service import RewardAttemptService
from app.services.reward_settlement_service import RewardSettlementService

pytestmark = pytest.mark.integration
flow = base.flow
accounting = flow.accounting
signer = base.signer
treasury = base.treasury
payer = base.payer
usage_pg = base.usage_pg
usage_world = base.usage_world
world = base.world
funded = base.funded
offer = base.offer
maker = base.maker


class Operator:
    """The commands over one disposable ledger and an in-memory chain."""

    def __init__(self, maker, terms, treasury, network, tmp_path):
        self.terms, self.network, self.root = terms, network, tmp_path
        self.treasury = treasury
        self.sessions = flow.ShortSessions(maker)
        self.maker = maker
        self.worker = uuid4()
        self.height = 900
        self.sent = []
        self.receipt = None
        self.fresh_blockhash()
        self.log = []
        self.outputs = []

    def fresh_blockhash(self, last_valid=1000):
        self.blockhash, self.last_valid = str(Hash.new_unique()), last_valid

    def respond(self, request):
        assert self.sessions.open == 0
        body = json.loads(request.content)
        method, params = body["method"], body["params"]
        if method == "getLatestBlockhash":
            value = dict(blockhash=self.blockhash, lastValidBlockHeight=self.last_valid)
            return self.reply(dict(context=dict(slot=17), value=value))
        if method == "getBlockHeight" and params[0].keys() == {"commitment"}:
            return self.reply(self.height)
        if method == "getEpochInfo":
            return self.reply(dict(absoluteSlot=17, blockHeight=self.height))
        if method == "sendTransaction":
            self.wire = params[0]
            candidate = flow.parse_signed_candidate(self.wire)
            self.message = Message.from_bytes(candidate.message_bytes)
            self.sent.append(str(Signature.from_bytes(candidate.first_signature)))
            return self.reply(self.sent[-1])
        if method == "getSignatureStatuses":
            return self.reply(
                dict(context=dict(slot=18), value=[{"confirmationStatus": "confirmed"}])
            )
        if method == "getTransaction":
            return self.reply(self.receipt)
        if method == "getSlot":
            return self.reply(18)
        context = SimpleNamespace(recent_blockhash=self.blockhash)
        return flow.review_rpc(self.terms, self.treasury, context).handle_request(request)

    @staticmethod
    def reply(result):
        return httpx.Response(200, json=dict(jsonrpc="2.0", id=1, result=result))

    def directory(self, name="one"):
        path = self.root.resolve() / name
        path.mkdir(mode=0o700, exist_ok=True)
        return path

    async def open_attempt(self, name="one"):
        """An attempt opened by the service, with its request stored for the commands."""
        directory = self.directory(name)
        with httpx.Client(transport=httpx.MockTransport(self.respond)) as client:
            attempts = RewardAttemptService(cast(Any, self.sessions), client, self.network)
            prepared = await attempts.prepare(self.terms.quote_id, self.worker, flow.FUNDED)
        assert not isinstance(prepared, str), prepared
        (directory / "request.json").write_text(prepared[0].model_dump_json())
        return directory

    async def run(self, *args, data=None, raw=None):
        command = args[0]
        if data is None:
            quote = {"quote_id": str(self.terms.quote_id)}
            funded = {"expected_usdt_raw": accounting.TOTAL}
            inputs = {"reconcile": quote, "expire": quote | funded, "dispatch": funded}
            data = inputs.get(command, {})
        out = io.StringIO()
        code = await cli.run(
            [str(a) for a in args],
            raw if raw is not None else json.dumps(data).encode(),
            out,
            session_factory=cast(Any, self.sessions),
            transport=httpx.MockTransport(self.respond),
        )
        result = json.loads(out.getvalue())
        assert set(result) == {"verdict"}
        self.outputs.append(out.getvalue())
        assert (code == 0) == (result["verdict"] == cli.SUCCESS.get(command))
        return result["verdict"]

    async def count(self, table):
        return await accounting.scalar(self.maker, f"SELECT count(*) FROM {table}")


@pytest.fixture
def settings(monkeypatch):
    value = SimpleNamespace(
        reward_usdt_dispatch_enabled=True, reward_usdt_network_config_path="pilot"
    )
    monkeypatch.setattr(cli, "get_settings", lambda: value)
    return value


@pytest.fixture
async def operator(maker, offer, treasury, signer, settings, tmp_path, monkeypatch):
    network, _ = await flow.reserve(maker, offer, treasury, signer)
    monkeypatch.setattr(cli, "load_network_config", lambda _: network)
    value = Operator(maker, offer, treasury, network, tmp_path)
    sink = logger.add(value.log.append, level="TRACE")
    yield value
    logger.remove(sink)


def sign(directory, payer):
    """Put the envelope of the stored request next to it, as the signer would."""
    request = json.loads((directory / "request.json").read_bytes())
    message = Message.from_bytes(base64.b64decode(request["unsigned_message_base64"]))
    wire = bytes(Transaction([payer], message, message.recent_blockhash))
    keys = ("intent_id", "worker_id", "epoch", "genesis_hash", "last_valid_block_height")
    encoded = base64.b64encode(wire).decode()
    envelope = {k: request[k] for k in keys} | dict(
        format_version=1, signed_transaction_base64=encoded
    )
    (directory / "envelope.json").write_text(json.dumps(envelope))
    return encoded


async def test_commands_pay_exactly_once(operator, payer):
    directory = await operator.open_attempt()
    wire = sign(directory, payer)
    assert await operator.run("dispatch", directory) == "submitted"
    assert await operator.run("dispatch", directory) == "already_dispatched"
    assert await operator.run("revoke", directory) == "already_dispatched"
    assert await operator.run("reconcile") == "not_finalized"
    operator.receipt = base.Pilot.landed(operator)
    assert await operator.run("reconcile") == "settled"
    assert await operator.run("expire") == "settled"
    assert len(operator.sent) == 1
    said = "".join(operator.outputs) + "".join(operator.log)
    said = "".join(line for line in said.splitlines() if "HTTP Request:" not in line)
    found = [s for s in (wire, operator.terms.wallet, "rpc.invalid") if s in said]
    assert not found, len(found)


async def test_revoked_attempt_is_not_sent_and_expires(operator, payer, monkeypatch):
    directory = await operator.open_attempt()
    sign(directory, payer)
    assert await operator.run("revoke", directory) == "revoked"
    assert await operator.run("dispatch", directory) == "lease_revoked"
    assert await operator.run("expire") == "not_expired"
    monkeypatch.setattr(RewardAttemptService, "expiry_wait_seconds", -100)
    operator.height = 1001
    assert await operator.run("expire") == "expired"
    assert not operator.sent


@pytest.mark.parametrize("problem", ["group", "readonly", "link", "relative", "missing", "file"])
async def test_unsafe_directory_is_refused(operator, problem, monkeypatch):
    path = operator.directory()
    monkeypatch.chdir(operator.root)
    if problem == "group":
        path.chmod(0o750)
    if problem == "readonly":
        path.chmod(0o500)
    if problem == "link":
        (operator.root / "alias").symlink_to(path)
        path = operator.root.resolve() / "alias"
    if problem == "relative":
        path = Path("one")
    if problem == "missing":
        path = path / "absent"
    if problem == "file":
        path = path / "plain"
        path.touch(mode=0o700)
    assert await operator.run("revoke", path) == "unsafe_directory"


def test_links_are_never_followed(tmp_path):
    path = tmp_path.resolve()
    path.chmod(0o700)
    (path / "request.json").write_bytes(b"first")
    (path / "envelope.json").symlink_to(path / "request.json")
    directory = cli.PrivateDirectory(str(path))
    with pytest.raises(OSError):
        directory.read("envelope.json")
    assert directory.read("request.json") == b"first"
    cli.os.close(directory.fd)


async def test_foreign_directory_is_refused(operator, monkeypatch):
    directory = operator.directory()
    owner = directory.stat().st_uid
    monkeypatch.setattr(cli.os, "geteuid", lambda: owner + 1)
    assert await operator.run("revoke", directory) == "unsafe_directory"


@pytest.mark.parametrize(("content", "verdict"), [(None, "no_request"), ("{}", "invalid_request")])
async def test_unusable_request_is_refused(operator, content, verdict):
    directory = operator.directory()
    if content:
        (directory / "request.json").write_text(content)
    assert await operator.run("revoke", directory) == verdict
    assert await operator.run("dispatch", directory) == verdict


async def test_switched_off_pilot_sends_nothing(operator, payer, settings, monkeypatch):
    directory = await operator.open_attempt()
    sign(directory, payer)
    settings.reward_usdt_dispatch_enabled = False
    with monkeypatch.context() as patch:
        patch.setattr(cli, "load_network_config", lambda _: pytest.fail("config read"))
        patch.setattr(cli, "storage", lambda *_: pytest.fail("database"))
        assert await operator.run("dispatch", directory) == "disabled"
    assert await operator.run("reconcile") == "not_sent"
    assert await operator.run("expire") == "not_expired"
    assert await operator.run("revoke", directory) == "revoked"
    assert not operator.sent


@pytest.mark.parametrize("outcome", [ConnectionResetError("secret"), KeyError("secret"), None])
async def test_broken_dispatch_asks_for_reconciliation(operator, payer, monkeypatch, outcome):
    directory = await operator.open_attempt()
    sign(directory, payer)
    broken = AsyncMock(side_effect=outcome, return_value="ledger_unavailable")
    monkeypatch.setattr(RewardSettlementService, "dispatch", broken)
    assert await operator.run("dispatch", directory) == "reconcile_required"
    assert "secret" not in "".join(operator.log)


async def test_reconcile_never_answers_for_an_older_attempt(operator, payer, monkeypatch):
    assert await operator.run("reconcile") == "absent"
    first = await operator.open_attempt()
    sign(first, payer)
    assert await operator.run("dispatch", first) == "submitted"
    operator.receipt = base.Pilot.landed(operator, err="failure")
    assert await operator.run("reconcile") == "failed"
    operator.fresh_blockhash(last_valid=1200)
    second = await operator.open_attempt("two")
    sign(second, payer)
    with monkeypatch.context() as patch:
        lost = AsyncMock(side_effect=ConnectionResetError)
        patch.setattr(RewardSettlementService, "_claim", lost)
        assert await operator.run("dispatch", second) == "reconcile_required"
    assert await operator.run("reconcile") == "not_sent"
    assert await operator.run("dispatch", second) == "submitted"
    assert len(set(operator.sent)) == 2


async def test_unforeseen_error_is_not_an_outcome(operator, monkeypatch):
    broken = AsyncMock(side_effect=KeyError("secret"))
    monkeypatch.setattr(RewardSettlementService, "reconcile", broken)
    assert await operator.run("reconcile") == "internal_error"
    assert "secret" not in "".join(operator.log)


async def test_damaged_envelope_is_not_dispatched(operator):
    directory = await operator.open_attempt()
    assert await operator.run("dispatch", directory) == "invalid_envelope"
    (directory / "envelope.json").symlink_to(directory / "request.json")
    assert await operator.run("dispatch", directory) == "invalid_envelope"
    assert not operator.sent and await operator.count("reward_usdt_dispatch") == 0


@pytest.mark.parametrize(
    "raw",
    [
        b"",
        b"[]",
        b'{"quote_id":"x"}',
        b'{"quote_id":"6f6e8a8e-0000-4000-8000-000000000001","more":1}',
        b'{"quote_id":"6f6e8a8e-0000-4000-8000-000000000001",'
        b'"quote_id":"6f6e8a8e-0000-4000-8000-000000000001"}',
        b'{"quote_id":"6f6e8a8e-0000-4000-8000-000000000001"}' + b" " * 8192,
    ],
)
async def test_bad_input_reaches_nothing(raw, monkeypatch):
    monkeypatch.setattr(cli, "load_network_config", lambda _: pytest.fail("config read"))
    out = io.StringIO()
    assert await cli.run(["reconcile"], raw, out) == 1
    assert json.loads(out.getvalue()) == {"verdict": "invalid_input"}


@pytest.mark.parametrize("args", [[], ["pay"], ["reconcile", "/x"], ["revoke"]])
async def test_bad_arguments(args):
    out = io.StringIO()
    assert await cli.run(args, b"{}", out) == 1
    assert json.loads(out.getvalue()) == {"verdict": "invalid_input"}


async def test_unusable_config_and_ledger_are_plain_verdicts(operator, monkeypatch):
    def refused():
        raise ConnectionRefusedError("secret")

    operator.sessions = refused
    assert await operator.run("reconcile") == "ledger_unavailable"
    monkeypatch.setattr(cli, "load_network_config", Mock(side_effect=OSError("secret")))
    assert await operator.run("reconcile") == "configuration_error"
    assert "secret" not in "".join(operator.log)


def test_unusable_settings_are_a_verdict_not_a_traceback():
    done = subprocess.run(
        [sys.executable, "-m", "app.cli.reward_settlement", "reconcile"],
        input=b"{}",
        capture_output=True,
        cwd=Path(__file__).resolve().parents[1],
        env={"SECRET_KEY": "short", "PATH": "/usr/bin:/bin"},
        timeout=60,
    )
    assert done.stdout == b'{"verdict": "configuration_error"}\n'
    assert done.returncode == 1 and b"Traceback" not in done.stderr
