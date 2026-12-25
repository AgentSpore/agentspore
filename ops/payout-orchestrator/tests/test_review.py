"""Rehearse staged review with synthetic requests and no signer or network."""

import hashlib
import json
import uuid
from dataclasses import replace
from datetime import UTC, datetime

import pytest

from payout_orchestrator import cli
from payout_orchestrator.config import ConfigError, load_config
from payout_orchestrator.executor import ExecutorError
from payout_orchestrator.journal import Journal
from payout_orchestrator.review import snapshot
from payout_orchestrator.tick import Tick

from .fakes import INTENT, OTHER
from .test_tick import backend as backend
from .test_tick import clock as clock
from .test_tick import config as config


def test_queue_survives_restart_and_mode_change(config, backend, clock):
    journal = Journal(config.journal_path)
    for mode in (True, True, False):
        cfg = replace(config, review_only=mode)
        assert Tick(cfg, backend, journal, clock).run() == 0
        assert journal.held_entries()[INTENT]["hold"] == "awaiting_review"
        assert not backend.sign_calls and not backend.sends and not backend.attempts
    assert backend.compiles == 1


@pytest.mark.parametrize("kind", ["prepared", "signed"])
def test_review_does_not_dispatch_existing_material(config, backend, clock, kind):
    journal = Journal(config.journal_path)
    if kind == "prepared":
        backend.attempts[INTENT] = {"public": {"epoch": 1}}
    else:
        (config.handoff_dir / f"{INTENT}.1.signed.json").write_text("private")
    assert Tick(replace(config, review_only=True), backend, journal, clock).run() == 0
    assert journal.held_entries()[INTENT]["hold"] == "review_reconcile"
    assert not backend.sends and not backend.sign_calls
    assert not {"prepare-commit", "auto-compile", "link"} & set(backend.calls)


def test_review_only_requires_a_boolean(tmp_path):
    path = tmp_path / "test.json"
    values = dict.fromkeys(
        ["container", "worker_id", "handoff_dir", "journal_path", "pause_path"], "x"
    )
    path.write_text(json.dumps(values | {"per_tick": 1, "review_only": "false"}))
    with pytest.raises(ConfigError):
        load_config(path)


@pytest.fixture
def staged(config, backend, clock, monkeypatch):
    cfg = replace(config, review_only=True)
    journal = Journal(cfg.journal_path)
    assert Tick(cfg, backend, journal, clock).run() == 0
    backend.height = 100
    backend.calls.clear()
    expiry = datetime.fromtimestamp(clock.now + 90, UTC).isoformat()
    lease = backend._lease_show([], {"intent_id": INTENT}) | {
        "intent_id": INTENT,
        "state": "claimed",
        "expires_at": expiry,
    }
    monkeypatch.setattr(backend, "_lease_show", lambda args, body: lease)
    monkeypatch.setattr("payout_orchestrator.review.time.time", clock)
    return cfg, journal, lease, cfg.handoff_dir / f"{INTENT}.1.request.json"


def test_read_only_snapshot(staged, backend, monkeypatch, capsys):
    cfg, journal, lease, request = staged
    before = cfg.journal_path.read_bytes()
    capsys.readouterr()
    monkeypatch.setattr(cli, "load_config", lambda _: cfg)
    monkeypatch.setattr(cli, "DockerExecutor", lambda *_: backend)
    assert cli.main(["review", "synthetic"]) == 0
    assert json.loads(capsys.readouterr().out) == {
        "items": [
            {
                "intent_id": INTENT,
                "status": "review",
                "blocks_left": 150,
                "seconds_left": 90,
                "lease_expires_at": lease["expires_at"],
                "request_sha256": hashlib.sha256(request.read_bytes()).hexdigest(),
            }
        ]
    }
    assert cfg.journal_path.read_bytes() == before
    assert backend.calls == ["attempt-show", "lease-show"]
    assert snapshot(cfg, backend, journal)[0]["status"] == "review"


@pytest.mark.parametrize(
    "case,expected",
    [
        ("intent", "stale"),
        ("worker", "stale"),
        ("epoch", "stale"),
        ("lease", "expired"),
        ("height", "expired"),
        ("offline", "unknown"),
        ("changed", "changed"),
        ("broken", "unknown"),
        ("link", "unknown"),
        ("missing", "unknown"),
        ("signed", "reconcile"),
        ("attempt", "reconcile"),
        ("malformed", "unknown"),
    ],
)
def test_review_withholds_digest_for_unusable_requests(staged, backend, clock, case, expected):
    cfg, journal, lease, request = staged
    if case == "intent":
        lease["intent_id"] = OTHER
    elif case == "worker":
        lease["worker_id"] = OTHER
    elif case == "epoch":
        lease["epoch"] = 2
    elif case == "lease":
        clock.now += 90
    elif case == "height":
        backend.height = 250
    elif case == "offline":
        backend.height = None
    elif case == "changed":
        request.write_bytes(request.read_bytes() + b"\n")
    elif case == "broken":
        request.write_text("invalid")
    elif case == "link":
        request.symlink_to(request.rename(request.with_suffix(".old")))
    elif case == "missing":
        request.unlink()
    elif case == "signed":
        (cfg.handoff_dir / f"{INTENT}.1.signed.json").touch()
    elif case == "attempt":
        backend.show_script = ["found"]
    else:
        lease["expires_at"] = "bad"
    assert snapshot(cfg, backend, journal) == [{"intent_id": INTENT, "status": expected}]
    assert not backend.sign_calls and not backend.sends


def test_bad_journal_is_not_an_empty_queue(staged, backend, monkeypatch, capsys):
    cfg, _, _, _ = staged
    cfg.journal_path.write_text("private")
    capsys.readouterr()
    monkeypatch.setattr(cli, "load_config", lambda _: cfg)
    monkeypatch.setattr(cli, "DockerExecutor", lambda *_: backend)
    assert cli.main(["review", "synthetic"]) == 3
    assert capsys.readouterr().err == "review unavailable\n"
    assert not backend.calls


def test_interrupted_staging_cannot_fall_through_to_signing(config, backend, clock):
    journal = Journal(config.journal_path)

    def fail_fetch(step):
        if step == "fetch":
            raise OSError()

    backend.hook = fail_fetch
    assert Tick(replace(config, review_only=True), backend, journal, clock).run() == 0
    assert journal.held_entries()[INTENT]["hold"] == "review_reconcile"
    backend.hook = None
    assert Tick(config, backend, journal, clock).run() == 0
    assert not backend.sign_calls and not backend.sends


def test_slow_height_check_and_late_signature(staged, backend, clock, monkeypatch):
    cfg, journal, _, _ = staged

    def delayed():
        clock.now += 120
        return 101

    monkeypatch.setattr(backend, "block_height", delayed)
    assert snapshot(cfg, backend, journal)[0] == {"intent_id": INTENT, "status": "expired"}

    def signed_during_lookup():
        (cfg.handoff_dir / f"{INTENT}.1.signed.json").touch()
        return 101

    monkeypatch.setattr(backend, "block_height", signed_during_lookup)
    assert snapshot(cfg, backend, journal)[0] == {"intent_id": INTENT, "status": "reconcile"}


@pytest.mark.parametrize("prior_epoch,height", [(1, 100), (1, 500), (1, None), (2, 501)])
def test_review_preserves_prior_signing_window(config, backend, clock, prior_epoch, height):
    config.journal_path.parent.mkdir()
    journal = Journal(config.journal_path)
    journal.put(INTENT, prior_epoch, 500, clock())
    backend.epoch = 1
    backend._claim([], {"intent_id": INTENT, "worker_id": config.worker_id})
    backend.height = height
    assert Tick(replace(config, review_only=True), backend, journal, clock).run() == 0
    assert journal.held_entries()[INTENT]["hold"] == "review_reconcile"
    assert journal.held_entries()[INTENT]["lvbh"] == 500
    assert not backend.compiles and not backend.sign_calls and not backend.sends


def test_unheld_intent_after_four_review_ticks(config, backend, clock):
    cfg = replace(config, review_only=True, per_tick=1)
    journal = Journal(cfg.journal_path)
    backend.intents = [str(uuid.UUID(int=i)) for i in range(1, 6)]
    for _ in range(4):
        assert Tick(cfg, backend, journal, clock).run() == 0
    assert len(journal.held_entries()) == 4
    assert not backend.sign_calls
    assert Tick(replace(cfg, review_only=False), backend, journal, clock).run() == 0
    assert backend.intents[-1] in backend.claims
    assert len(journal.held_entries()) == 4


@pytest.mark.parametrize("first", [True, False])
def test_conflicting_review_modes_are_rejected(tmp_path, first):
    path = tmp_path / "test.json"
    values = dict.fromkeys(
        ["container", "worker_id", "handoff_dir", "journal_path", "pause_path"], "x"
    )
    data = json.dumps(values | {"per_tick": 1, "review_only": first})
    path.write_text(data)
    assert load_config(path).review_only is first
    path.write_text(data[:-1] + ', "review_only": ' + json.dumps(not first) + "}")
    with pytest.raises(ConfigError):
        load_config(path)


def fetched_limit(config, backend, clock, monkeypatch) -> str:
    seen = []
    original = backend.cli
    monkeypatch.setattr(
        backend,
        "cli",
        lambda module, args, *rest: seen.append(args) or original(module, args, *rest),
    )
    assert Tick(config, backend, Journal(config.journal_path), clock).run() == 0
    return next(args[-1] for args in seen if "--limit" in args)


def test_ordinary_holds_do_not_widen_the_default_scan(config, backend, clock, monkeypatch):
    config.journal_path.parent.mkdir()
    journal = Journal(config.journal_path)
    for i in range(1, 8):
        journal.hold(str(uuid.UUID(int=i)), "request_malformed", clock())
    assert fetched_limit(config, backend, clock, monkeypatch) == str(config.per_tick * 4)
    journal.hold(OTHER, "awaiting_review", clock())
    journal.hold(INTENT, "review_reconcile", clock())
    assert fetched_limit(config, backend, clock, monkeypatch) == str(config.per_tick * 4 + 2)


@pytest.mark.parametrize("body", ["{bad", '{"x": null}', '{"x": {"hold": ["y"]}}', "[]"])
def test_unusual_journal_never_stops_the_scan(config, backend, clock, monkeypatch, body):
    config.journal_path.parent.mkdir()
    config.journal_path.write_text(body)
    assert fetched_limit(config, backend, clock, monkeypatch) == str(config.per_tick * 4)


@pytest.mark.parametrize("prior", [False, True])
def test_refused_compile_is_retried_on_the_next_tick(config, backend, clock, monkeypatch, prior):
    cfg = replace(config, review_only=True)
    cfg.journal_path.parent.mkdir()
    journal = Journal(cfg.journal_path)
    if prior:
        journal.put(INTENT, 7, 50, clock())
        backend.height = 51
    before = journal.get(INTENT)
    original = backend.cli

    def refuse(module, args, *rest):
        if args[0] == "auto-compile":
            return {"verdict": "insufficient_sol"}
        return original(module, args, *rest)

    with monkeypatch.context() as patch:
        patch.setattr(backend, "cli", refuse)
        assert Tick(cfg, backend, journal, clock).run() == 0
    assert journal.get(INTENT) == before
    assert Tick(cfg, backend, journal, clock).run() == 0
    assert journal.held_entries()[INTENT]["hold"] == "awaiting_review"
    assert backend.compiles == 1 and not backend.sign_calls


def test_unconfirmed_compile_keeps_the_hold(config, backend, clock, monkeypatch):
    cfg = replace(config, review_only=True)
    original = backend.cli

    def broken(module, args, *rest):
        if args[0] == "auto-compile":
            raise ExecutorError("timeout")
        return original(module, args, *rest)

    monkeypatch.setattr(backend, "cli", broken)
    journal = Journal(cfg.journal_path)
    assert Tick(cfg, backend, journal, clock).run() == 0
    assert journal.held_entries()[INTENT]["hold"] == "review_reconcile"
