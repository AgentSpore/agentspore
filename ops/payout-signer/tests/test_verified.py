"""Synthetic approval rehearsal without network or real funds."""

import hashlib
import json
import os
import time
from concurrent.futures import ThreadPoolExecutor

import pytest

from payout_signer.approvals import decide
from payout_signer.ledger import Ledger
from payout_signer.signer import sign_request
from payout_signer.term_approvals import approve_terms
from payout_signer.verdict import Verdict
from payout_signer.verified import main

from .test_terms import case as case
from .test_terms import change
from .test_usdt import usdt as usdt


@pytest.fixture
def pilot(usdt, case, monkeypatch):
    paths, _ = case
    directory = usdt.root / "approvals"
    directory.mkdir(mode=0o700)
    usdt.write_config(asset="usdt-solana", approval_dir=str(directory))
    digest = hashlib.sha256(paths[2].read_bytes()).hexdigest()
    evidence = usdt.root / "evidence"
    row = json.loads(paths[0].read_bytes())
    link = json.loads(paths[1].read_bytes())
    evidence.write_text(
        json.dumps(
            {
                **row,
                **{k: link[k] for k in ("intent_id", "worker_id", "epoch", "payer")},
                "request_sha256": digest,
                "checked_at": 100,
                "lease_expires_at": 160,
                "height": 924,
                "prior_outcome": None,
                "status": "review",
                "result": "matched",
                "reserved_raw": "300",
                "available_raw": "500",
                "paid_raw": "200",
                "expected_usdt_raw": "1000",
                "treasury_usdt_raw": "800",
            }
        )
    )
    monkeypatch.setattr(time, "time", lambda: 101)
    approve_terms(directory, paths[0])
    return [directory, *paths, evidence], digest


def approve(files):
    return main(list(map(str, files)))


def assert_only_terms(files):
    """A refused verification leaves nothing beyond the human's terms approval."""
    quote = json.loads(files[1].read_bytes())["quote_id"]
    assert [p.name for p in files[0].iterdir()] == [f"terms-{quote}"]


def test_digest_alone_never_approves_usdt(pilot, usdt):
    files, digest = pilot
    assert decide(files[0], digest, revoke=False)
    assert sign_request(usdt.config, files[3], usdt.root / "out") is Verdict.REJECTED
    assert approve(files) == 0
    assert sign_request(usdt.config, files[3], usdt.root / "ok") is Verdict.SIGNED
    assert sign_request(usdt.config, files[3], usdt.root / "retry") is Verdict.REPLAYED
    assert decide(files[0], digest, revoke=True)
    assert approve(files) == 1
    assert sign_request(usdt.config, files[3], usdt.root / "no") is Verdict.REJECTED


@pytest.mark.parametrize(
    ("key", "value"),
    [
        ("checked_at", 71),
        ("checked_at", 102),
        ("lease_expires_at", 101),
        ("height", 925),
        ("height", True),
        ("epoch", True),
        ("epoch", 2),
        ("status", "expired"),
        ("result", "unverified"),
        ("request_sha256", "x"),
        ("payer", "x"),
        ("wallet", "x"),
        ("quote_id", "x"),
        ("worker_id", "x"),
        ("intent_id", "x"),
        ("usdt_raw", "99"),
        ("reserved_raw", "301"),
        ("treasury_usdt_raw", "799"),
        ("expected_usdt_raw", "800"),
        ("paid_raw", "201"),
        ("available_raw", "0500"),
        ("extra", "private"),
    ],
)
def test_bad_proof(pilot, key, value, capsys):
    files, _ = pilot
    change(files[4], **{key: value})
    assert approve(files) == 1
    assert capsys.readouterr().out == "verification_failed\n"
    assert_only_terms(files)


def test_shortfall_and_bad_terms(pilot):
    files, _ = pilot
    change(files[4], reserved_raw="99", available_raw="701")
    assert approve(files) == 1
    change(files[4], reserved_raw="300", available_raw="500", usdt_raw="101")
    change(files[1], usdt_raw="101")
    assert approve(files) == 1
    assert_only_terms(files)


@pytest.mark.parametrize("end", [105, 130])
def test_expiry_blocks_replay(pilot, usdt, monkeypatch, end):
    files, _ = pilot
    change(files[4], lease_expires_at=end if end == 105 else 200)
    assert approve(files) == 0
    assert sign_request(usdt.config, files[3], usdt.root / "ok") is Verdict.SIGNED
    monkeypatch.setattr(time, "time", lambda: end)
    assert sign_request(usdt.config, files[3], usdt.root / "no", now=101) is Verdict.REJECTED


def test_quote_cannot_authorize_two_files(pilot):
    files, _ = pilot
    other = list(files)
    for i in (3, 4):
        other[i] = files[i].with_suffix(".copy")
        other[i].write_bytes(files[i].read_bytes() + b" ")
    change(other[4], request_sha256=hashlib.sha256(other[3].read_bytes()).hexdigest())
    with ThreadPoolExecutor(2) as pool:
        assert sorted(pool.map(approve, [files, other])) == [0, 1]


def test_interrupted_publication_cannot_be_bypassed(pilot, usdt, monkeypatch):
    files, digest = pilot
    assert approve(files) == 0
    assert approve(files) == 0

    def fail(*args, **kwargs):
        raise OSError

    with monkeypatch.context() as patch:
        patch.setattr("payout_signer.verified.os.replace", fail)
        assert approve(files) == 1
    assert decide(files[0], digest, revoke=False)
    assert sign_request(usdt.config, files[3], usdt.root / "out") is Verdict.REJECTED
    assert not (usdt.root / "out").exists()
    assert approve(files) == 0
    assert sign_request(usdt.config, files[3], usdt.root / "fresh") is Verdict.SIGNED


def test_expired_during_publication(pilot, usdt, monkeypatch):
    files, _ = pilot
    ticks = iter([101, 101, 130])
    monkeypatch.setattr(time, "time", lambda: next(ticks, 130))
    assert approve(files) == 1
    assert list(files[0].glob("*.verified"))
    monkeypatch.setattr(time, "time", lambda: 102)
    assert sign_request(usdt.config, files[3], usdt.root / "out") is Verdict.REJECTED


def test_relabeling_request_is_blocked(pilot):
    files, _ = pilot
    assert approve(files) == 0
    for p in (files[1], files[2], files[4]):
        change(p, quote_id="11111111-1111-4111-8111-111111111111")
    approve_terms(files[0], files[1])
    assert approve(files) == 1


@pytest.mark.parametrize("replay", [False, True])
def test_expiry_inside_ledger_check(pilot, usdt, monkeypatch, replay):
    files, _ = pilot
    assert approve(files) == 0
    if replay:
        assert sign_request(usdt.config, files[3], usdt.root / "ok") is Verdict.SIGNED
    original = Ledger.has

    def delayed(self, digest):
        monkeypatch.setattr(time, "time", lambda: 130)
        return original(self, digest)

    monkeypatch.setattr(Ledger, "has", delayed)
    assert sign_request(usdt.config, files[3], usdt.root / "late") is Verdict.REJECTED
    assert not (usdt.root / "late").exists()


def test_impossible_spl_balance_refused_before_binding(pilot):
    files, _ = pilot
    change(
        files[-1],
        available_raw=str(2**64 - 300),
        expected_usdt_raw=str(2**64),
        treasury_usdt_raw=str(2**64),
    )
    assert approve(files) == 1
    assert_only_terms(files)


@pytest.mark.parametrize("published", [0, 1])
def test_interrupted_binding_can_be_retried(pilot, usdt, monkeypatch, published):
    """A stop before the final name exists must not strand the quote."""
    files, digest = pilot
    real, calls = os.fdopen, []

    def interrupted(fd, mode):
        if mode == "wb":
            calls.append(fd)
            if len(calls) > published:
                os.close(fd)
                raise OSError
        return real(fd, mode)

    with monkeypatch.context() as patch:
        patch.setattr("payout_signer.verified.os.fdopen", interrupted)
        assert approve(files) == 1
    assert not (files[0] / f"{digest}.verified").exists()
    assert approve(files) == 0
    assert sign_request(usdt.config, files[3], usdt.root / "out") is Verdict.SIGNED
