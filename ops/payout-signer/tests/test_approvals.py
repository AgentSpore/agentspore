"""Approval decisions apply to the exact offline request, including retries."""

import errno
import fcntl
import hashlib
import json
import os
import sys
import threading
from concurrent.futures import ThreadPoolExecutor

import pytest

from payout_signer import signer
from payout_signer.approvals import decide, main
from payout_signer.ledger import Ledger
from payout_signer.signer import sign_request
from payout_signer.verdict import Verdict


@pytest.fixture
def gated(env):
    directory = env.root / "approvals"
    directory.mkdir(mode=0o700)
    env.write_config(approval_dir=str(directory))
    request = env.request(env.message())
    return directory, request, hashlib.sha256(request.read_bytes()).hexdigest()


def test_missing_approval_does_not_consume_limits(env, gated):
    _, request, _ = gated
    target = env.root / "out.json"
    assert sign_request(env.config, request, target, now=1) is Verdict.REJECTED
    assert not target.exists()
    with Ledger.locked(env.ledger) as ledger:
        assert ledger.usage(2).transfers == 0


def test_revoke_blocks_replay_and_reapproval(env, gated):
    directory, request, digest = gated
    assert decide(directory, digest, revoke=False)
    assert decide(directory, digest, revoke=False)
    assert sign_request(env.config, request, env.root / "first", now=1) is Verdict.SIGNED
    assert sign_request(env.config, request, env.root / "again", now=2) is Verdict.REPLAYED
    assert decide(directory, digest, revoke=True)
    assert decide(directory, digest, revoke=True)
    assert not decide(directory, digest, revoke=False)
    assert sign_request(env.config, request, env.root / "blocked", now=3) is Verdict.REJECTED
    assert not (env.root / "blocked").exists()
    with Ledger.locked(env.ledger) as ledger:
        assert ledger.usage(4).transfers == 1


@pytest.mark.parametrize("field", ["worker_id", "intent_id", "epoch", "last_valid_block_height"])
def test_changed_context_needs_its_own_approval(env, gated, field):
    directory, request, digest = gated
    assert decide(directory, digest, revoke=False)
    body = json.loads(request.read_bytes())
    body[field] = {
        "epoch": 2,
        "last_valid_block_height": "1001",
    }.get(field, "dedadbee-369f-4879-b1c2-0fc26eb21c20")
    request.write_text(json.dumps(body))
    assert sign_request(env.config, request, env.root / "changed") is Verdict.REJECTED


def test_revoke_before_approval_is_terminal(env, gated):
    directory, request, digest = gated
    assert decide(directory, digest, revoke=True)
    assert not decide(directory, digest, revoke=False)
    assert sign_request(env.config, request, env.root / "out") is Verdict.REJECTED


@pytest.mark.parametrize("fault", ["relative", "missing", "writable", "link", "invalid", "nul"])
def test_broken_store_never_falls_back_to_legacy(env, gated, fault):
    directory, request, digest = gated
    assert decide(directory, digest, revoke=False)
    if fault == "relative":
        env.write_config(approval_dir="relative")
    elif fault == "missing":
        directory.rename(env.root / "moved")
    elif fault == "writable":
        directory.chmod(0o770)
    elif fault == "link":
        link = env.root / "alias"
        link.symlink_to(directory)
        env.write_config(approval_dir=str(link))
    elif fault == "nul":
        env.write_config(approval_dir="/bad\\u0000path")
    else:
        (directory / (digest + ".revoked")).symlink_to(env.root / "missing")
    assert sign_request(env.config, request, env.root / "out") is Verdict.CONFIG_ERROR
    assert not (env.root / "out").exists()


def test_revoke_during_ledger_wait_wins(env, gated, monkeypatch):
    directory, request, digest = gated
    assert decide(directory, digest, revoke=False)
    ready = threading.Event()
    decode = signer._decode_message

    def observed(*args):
        result = decode(*args)
        ready.set()
        return result

    monkeypatch.setattr(signer, "_decode_message", observed)
    with ThreadPoolExecutor() as pool:
        with Ledger.locked(env.ledger):
            pending = pool.submit(sign_request, env.config, request, env.root / "out", 1)
            assert ready.wait(10)
            assert decide(directory, digest, revoke=True)
        assert pending.result(timeout=10) is Verdict.REJECTED
    assert not (env.root / "out").exists()


def test_revoke_waits_for_in_progress_envelope(env, gated, monkeypatch):
    directory, request, digest = gated
    assert decide(directory, digest, revoke=False)
    writing, finish, revoking = threading.Event(), threading.Event(), threading.Event()
    write = signer._write_envelope

    def observed(*args):
        fd = os.open(directory, os.O_DIRECTORY | os.O_RDONLY)
        try:
            with pytest.raises(BlockingIOError):
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        finally:
            os.close(fd)
        writing.set()
        assert finish.wait(10)
        write(*args)

    def revoke():
        revoking.set()
        return decide(directory, digest, revoke=True)

    monkeypatch.setattr(signer, "_write_envelope", observed)
    with ThreadPoolExecutor(max_workers=2) as pool:
        pending = pool.submit(sign_request, env.config, request, env.root / "out", 1)
        assert writing.wait(10)
        decision = pool.submit(revoke)
        try:
            assert revoking.wait(10)
            assert not decision.done()
        finally:
            finish.set()
        assert pending.result(timeout=10) is Verdict.SIGNED
        assert decision.result(timeout=10)
    assert sign_request(env.config, request, env.root / "retry", now=2) is Verdict.REJECTED


def test_cli_exposes_only_decision(gated, monkeypatch, capsys):
    directory, _, digest = gated
    for action, value, expected, code in [
        ("approve", "../invalid", "decision_failed", 1),
        ("approve", digest, "approved", 0),
        ("revoke", digest, "revoked", 0),
        ("approve", digest, "revoked", 1),
    ]:
        monkeypatch.setattr(sys, "argv", ["approvals", action, str(directory), value])
        assert main() == code
        assert capsys.readouterr().out == expected + "\n"


def test_replacing_file_during_validation_does_not_change_approval(env, gated, monkeypatch):
    directory, request, digest = gated
    original = request.read_bytes()
    request.write_bytes(original + b"\n")
    assert decide(directory, digest, revoke=False)
    decode = signer._decode_message

    def replace(*args):
        request.write_bytes(original)
        return decode(*args)

    monkeypatch.setattr(signer, "_decode_message", replace)
    assert sign_request(env.config, request, env.root / "out") is Verdict.REJECTED
    assert not (env.root / "out").exists()


def test_signer_refuses_busy_store_without_spending_limit(env, gated):
    directory, request, digest = gated
    assert decide(directory, digest, revoke=False)
    target = env.root / "busy"
    fd = os.open(directory, os.O_DIRECTORY | os.O_RDONLY)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        assert sign_request(env.config, request, target, now=1) is Verdict.CONFIG_ERROR
    finally:
        os.close(fd)
    assert not target.exists()
    with Ledger.locked(env.ledger) as ledger:
        assert ledger.usage(2).transfers == 0


@pytest.mark.parametrize("point", ["pending", "approved", "publication"])
def test_failed_approval_sync_cannot_authorize(env, gated, monkeypatch, point):
    directory, request, digest = gated
    sync = os.fsync

    def readonly(*args, **kwargs):
        raise OSError(errno.EROFS, "synthetic read-only filesystem")

    def fail(fd):
        if point == "pending" or (directory / (digest + ".approved")).exists():
            patch.setattr(os, "open", readonly)
            raise OSError(errno.EIO, "synthetic I/O failure")
        sync(fd)

    with monkeypatch.context() as patch:
        patch.setattr(os, "unlink", readonly)
        if point != "publication":
            patch.setattr(os, "fsync", fail)
        with pytest.raises(OSError):
            decide(directory, digest, revoke=False)
    assert (directory / (digest + ".pending")).exists()
    target = env.root / "unconfirmed"
    assert sign_request(env.config, request, target, now=1) is Verdict.REJECTED
    assert not target.exists()
    with Ledger.locked(env.ledger) as ledger:
        assert ledger.usage(2).transfers == 0


def test_sync_error_does_not_remove_existing_decisions(env, gated, monkeypatch):
    directory, request, digest = gated
    assert decide(directory, digest, revoke=False)

    def fail(*args):
        raise OSError("synthetic I/O failure")

    with monkeypatch.context() as patch:
        patch.setattr(os, "fsync", fail)
        assert decide(directory, digest, revoke=False)
        assert (directory / (digest + ".approved")).exists()
        with pytest.raises(OSError):
            decide(directory, digest, revoke=True)
    assert sign_request(env.config, request, env.root / "withdrawn") is Verdict.REJECTED
