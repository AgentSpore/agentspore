"""Operator commands that open an attempt and collect the evidence the signer checks."""

import hashlib
import json
import time
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import pytest
import test_reward_settlement_cli as commands
from sqlalchemy import text

from app.cli import reward_settlement as cli
from app.services import reward_evidence_service as evidence
from app.services.reward_attempt_service import RewardAttemptService
from app.services.reward_evidence_service import RewardEvidenceService

pytestmark = pytest.mark.integration
flow = commands.flow
accounting = commands.accounting
signer = commands.signer
treasury = commands.treasury
payer = commands.payer
usage_pg = commands.usage_pg
usage_world = commands.usage_world
world = commands.world
funded = commands.funded
offer = commands.offer
maker = commands.maker
settings = commands.settings


class Collector(commands.Operator):
    """The same commands, with the inputs of `prepare` and a count of network calls."""

    calls = 0
    height_slot = 17

    def respond(self, request):
        self.calls += 1
        body = json.loads(request.content)
        if body["method"] == "getBlockHeight" and "minContextSlot" in body["params"][0]:
            # A node behind the requested slot refuses, as the real method does.
            behind = body["params"][0]["minContextSlot"] > self.height_slot
            return self.reply(None if behind else self.height)
        return super().respond(request)

    def inputs(self):
        return dict(
            quote_id=str(self.terms.quote_id),
            worker_id=str(self.worker),
            expected_usdt_raw=accounting.TOTAL,
        )

    async def run(self, *args, data=None, raw=None):
        if data is None and args[0] in ("terms", "prepare", "evidence"):
            data = self.inputs()
            if args[0] == "terms":
                data = {"quote_id": data["quote_id"]}
        return await super().run(*args, data=data, raw=raw)


def read(directory, name):
    return json.loads((directory / name).read_bytes())


@pytest.fixture
async def operator(maker, offer, treasury, signer, settings, tmp_path, monkeypatch):
    for package in ("payout-signer", "payout-orchestrator"):
        monkeypatch.syspath_prepend(
            str(Path(__file__).resolve().parents[2] / "ops" / package / "src")
        )
    network, _ = await flow.reserve(maker, offer, treasury, signer)
    monkeypatch.setattr(cli, "load_network_config", lambda _: network)
    return Collector(maker, offer, treasury, network, tmp_path)


def approve_and_sign(operator, directory, payer, monkeypatch):
    """What the operator and the signer do with the files the commands wrote."""
    decisions = operator.root / "decisions"
    decisions.mkdir(mode=0o700, exist_ok=True)
    names = ("reservation", "binding", "request", "evidence")
    paths = (decisions, *(directory / f"{n}.json" for n in names))
    envelope = flow.exercise_signer(operator.root, payer, paths, monkeypatch)
    (directory / "envelope.json").write_text(envelope.model_dump_json())
    return envelope


async def test_commands_pay_exactly_once(operator, payer, monkeypatch):
    directory = operator.directory()
    assert await operator.run("terms", directory) == "ready"
    quote = str(operator.terms.quote_id)
    row = dict(quote_id=quote, wallet=operator.terms.wallet, usdt_raw=operator.terms.usdt_raw)
    assert read(directory, "reservation.json") == row
    assert await operator.count("reward_usdt_attempts") == 0
    assert await operator.run("prepare", directory) == "ready"
    assert {p.name: p.stat().st_mode & 0o777 for p in directory.iterdir()} == {
        f"{name}.json": 0o600 for name in ("reservation", "binding", "request", "evidence")
    }
    proof = read(directory, "evidence.json")
    assert proof["prior_outcome"] is None and proof["height"] == 900
    request = (directory / "request.json").read_bytes()
    assert proof["request_sha256"] == hashlib.sha256(request).hexdigest()
    approve_and_sign(operator, directory, payer, monkeypatch)
    assert await operator.run("dispatch", directory) == "submitted"
    assert await operator.run("dispatch", directory) == "already_dispatched"
    assert await operator.run("reconcile") == "not_finalized"
    operator.receipt = commands.base.Pilot.landed(operator)
    assert await operator.run("reconcile") == "settled"
    assert await operator.run("evidence", directory) == "attempt_closed"
    assert await operator.run("expire") == "settled"
    assert len(operator.sent) == 1
    said = "".join(operator.outputs) + "".join(operator.log)
    wire = read(directory, "envelope.json")["signed_transaction_base64"]
    said = "".join(line for line in said.splitlines() if "HTTP Request:" not in line)
    found = [s for s in (wire, operator.terms.wallet, "rpc.invalid") if s in said]
    assert not found, len(found)


async def test_second_attempt_proves_the_first_expired(operator, payer, monkeypatch):
    first = operator.directory()
    assert await operator.run("prepare", first) == "ready"
    monkeypatch.setattr(RewardAttemptService, "expiry_wait_seconds", -100)
    operator.height = 1001
    assert await operator.run("expire") == "expired"
    operator.fresh_blockhash(last_valid=1200)
    second = operator.directory("two")
    assert await operator.run("prepare", second) == "ready"
    assert read(second, "evidence.json")["prior_outcome"] == "expired"
    assert read(second, "binding.json")["epoch"] == 2
    approve_and_sign(operator, second, payer, monkeypatch)
    async with operator.maker.begin() as db:
        await db.execute(text("ALTER TABLE reward_usdt_attempts DROP CONSTRAINT attempt_follows"))
        await db.execute(text("ALTER TABLE reward_usdt_outcomes DISABLE TRIGGER USER"))
        await db.execute(text("DELETE FROM reward_usdt_outcomes"))
    assert await operator.run("evidence", second) == "prior_unresolved"


def test_new_files_are_never_overwritten(tmp_path):
    path = tmp_path.resolve()
    path.chmod(0o700)
    directory = cli.PrivateDirectory(str(path))
    directory.create("request.json", b"first")
    with pytest.raises(FileExistsError):
        directory.create("request.json", b"second")
    assert directory.read("request.json") == b"first"
    cli.os.close(directory.fd)


@pytest.mark.parametrize(
    ("name", "verdict"),
    [
        ("request.json", "request_exists"),
        ("binding.json", "request_exists"),
        ("reservation.json", "reservation_mismatch"),
    ],
)
async def test_used_directory_opens_no_attempt(operator, name, verdict):
    directory = operator.directory()
    (directory / name).write_text("{}")
    assert await operator.run("prepare", directory) == verdict
    assert (directory / name).read_text() == "{}"
    assert await operator.count("reward_usdt_attempts") == 0


@pytest.mark.parametrize(
    ("problem", "verdict"),
    [
        ("closed", "attempt_closed"),
        ("revoked", "lease_revoked"),
        ("claimed", "already_dispatched"),
        ("lapsed", "lease_expired"),
        ("other_file", "request_mismatch"),
        ("other_worker", "request_mismatch"),
        ("treasury", "unverified"),
        ("stale_node", "unverified"),
        ("height", "expired"),
        ("node_down", "rpc_unverified"),
        ("height_behind", "rpc_unverified"),
        ("other_binding", "binding_mismatch"),
        ("no_request", "no_request"),
        ("bad_request", "invalid_request"),
        ("other_chain", "rpc_unverified"),
    ],
)
async def test_evidence_is_refused_and_the_old_file_stays(operator, problem, verdict):
    directory = operator.directory()
    assert await operator.run("prepare", directory) == "ready"
    old = (directory / "evidence.json").read_bytes()
    data = operator.inputs()
    changes = {
        "closed": "INSERT INTO reward_usdt_outcomes(quote_id,epoch,kind,finalized_slot)"
        " SELECT quote_id,epoch,'expired',17 FROM reward_usdt_attempts",
        "claimed": "INSERT INTO reward_usdt_decisions(quote_id,epoch,authorized)"
        " SELECT quote_id,epoch,true FROM reward_usdt_attempts",
        "lapsed": "UPDATE reward_usdt_attempts SET expires_at=clock_timestamp()",
    }
    if problem in changes:
        async with operator.maker.begin() as db:
            for table in ("attempts", "decisions", "outcomes"):
                await db.execute(text(f"ALTER TABLE reward_usdt_{table} DISABLE TRIGGER USER"))
            await db.execute(text(changes[problem]))
    if problem == "revoked":
        assert await operator.run("revoke", directory) == "revoked"
    if problem == "other_file":
        with (directory / "request.json").open("a") as handle:
            handle.write("\n")
    if problem == "other_worker":
        data["worker_id"] = str(uuid4())
    if problem == "treasury":
        operator.treasury["info"]["tokenAmount"]["amount"] = "2"
    if problem == "stale_node":
        operator.treasury["age"] = 91
    if problem == "height":
        operator.height = 940
    if problem == "node_down":
        operator.height = None
    if problem == "height_behind":
        operator.height_slot = 16
    if problem == "other_binding":
        (directory / "binding.json").write_text("{}")
    if problem == "no_request":
        (directory / "request.json").unlink()
    if problem == "bad_request":
        (directory / "request.json").write_text("{}")
    if problem == "other_chain":
        operator.treasury["genesis"] = "different"
    before = operator.calls
    assert await operator.run("evidence", directory, data=data) == verdict
    # What the ledger alone can refuse never reaches the network.
    if verdict in ("attempt_closed", "lease_revoked", "already_dispatched", "lease_expired"):
        assert operator.calls == before
    assert (directory / "evidence.json").read_bytes() == old


async def test_interrupted_prepare_is_completed(operator, payer, monkeypatch):
    directory = operator.directory()
    create = cli.PrivateDirectory.create

    def full_disk(self, name, data):
        if name == "binding.json":
            raise OSError("no space")
        create(self, name, data)

    with monkeypatch.context() as patch:
        patch.setattr(cli.PrivateDirectory, "create", full_disk)
        assert await operator.run("prepare", directory) == "storage_error"
    assert (directory / "request.json").exists() and not (directory / "binding.json").exists()
    assert await operator.run("evidence", directory) == "ready"
    approve_and_sign(operator, directory, payer, monkeypatch)
    assert await operator.run("dispatch", directory) == "submitted"


async def test_evidence_is_rebuilt_from_the_ledger_and_the_chain(operator):
    directory = operator.directory()
    assert await operator.run("prepare", directory) == "ready"
    (directory / "evidence.json").write_text("{}")
    operator.height = 901
    assert await operator.run("evidence", directory) == "ready"
    assert read(directory, "evidence.json")["height"] == 901
    assert len(list(directory.iterdir())) == 4


async def test_evidence_age_and_lease_are_never_overstated(operator, monkeypatch):
    directory = operator.directory()
    assert await operator.run("prepare", directory) == "ready"
    # A clock that moves with every network call shows when the cutoff was taken.
    monkeypatch.setattr(evidence, "time", SimpleNamespace(time=lambda: 1000 + operator.calls))
    before = operator.calls
    assert await operator.run("evidence", directory) == "ready"
    proof = read(directory, "evidence.json")
    assert proof["checked_at"] == 1000 + before < 1000 + operator.calls
    ends = "SELECT floor(extract(epoch FROM expires_at))::bigint FROM reward_usdt_attempts"
    assert proof["lease_expires_at"] <= await accounting.scalar(operator.maker, ends) + 1
    assert proof["lease_expires_at"] > time.time()


async def test_revocation_during_the_chain_reads_stops_the_evidence(operator, monkeypatch):
    directory = operator.directory()
    assert await operator.run("prepare", directory) == "ready"
    old = (directory / "evidence.json").read_bytes()
    observe = RewardEvidenceService._observe

    async def revoked_meanwhile(service, request):
        seen = await observe(service, request)
        assert await operator.run("revoke", directory) == "revoked"
        return seen

    monkeypatch.setattr(RewardEvidenceService, "_observe", revoked_meanwhile)
    assert await operator.run("evidence", directory) == "lease_revoked"
    assert (directory / "evidence.json").read_bytes() == old


async def test_switched_off_pilot_opens_no_attempt(operator, settings, monkeypatch):
    directory = operator.directory()
    assert await operator.run("prepare", directory) == "ready"
    settings.reward_usdt_dispatch_enabled = False
    with monkeypatch.context() as patch:
        patch.setattr(cli, "load_network_config", lambda _: pytest.fail("config read"))
        patch.setattr(cli, "storage", lambda *_: pytest.fail("database"))
        assert await operator.run("prepare", operator.directory("two")) == "disabled"
    assert await operator.run("terms", operator.directory("three")) == "ready"
    assert await operator.run("evidence", directory) == "ready"
