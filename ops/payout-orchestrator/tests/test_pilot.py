import fcntl
import json
import os
import stat
from pathlib import Path

import pytest

from payout_orchestrator import cli
from payout_orchestrator.config import ConfigError, PilotConfig, load_pilot_config
from payout_orchestrator.executor import ExecutorError
from payout_orchestrator.pilot import Pilot

from .pilot_fakes import AMOUNT, QUOTE, WALLET, WIRE, FakeHost

WORKER = "00000000-0000-4000-8000-000000000001"
FULL_PATH = ["reconcile", "mkdir", "prepare", "fetch", "fetch", "fetch", "fetch"]
FULL_PATH += ["verify", "stop", "sign", "stop", "put", "dispatch", "reconcile", "remove"]


class Clock:
    def __init__(self) -> None:
        self.now = 0.0
        self.sleeps: list[float] = []

    def __call__(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)
        self.now += seconds


@pytest.fixture
def config(tmp_path: Path) -> PilotConfig:
    for name, mode in (("in", 0o2750), ("out", 0o2770)):
        directory = tmp_path / name
        directory.mkdir()
        os.chown(directory, -1, os.getgid())
        directory.chmod(mode)
    return PilotConfig(
        container="backend",
        worker_id=WORKER,
        input_dir=tmp_path / "in",
        output_dir=tmp_path / "out",
        pause_path=tmp_path / "pause",
        lock_path=tmp_path / "pilot.lock",
        reconcile_wait_seconds=20,
    )


@pytest.fixture
def host(config: PilotConfig) -> FakeHost:
    return FakeHost(config.input_dir, config.output_dir)


@pytest.fixture
def clock() -> Clock:
    return Clock()


@pytest.fixture
def run(config, host, clock, capsys):
    def invoke(quote: str = QUOTE, amount: str = AMOUNT) -> tuple[int, dict]:
        code = Pilot(config, host, clock, clock.sleep).run(quote, amount)
        lines = capsys.readouterr().out.splitlines()
        assert len(lines) == 1
        return code, json.loads(lines[0])

    return invoke


def test_full_path_settles_in_order(run, host, config):
    assert run() == (0, {"verdict": "settled", "step": "reconcile"})
    assert host.calls == FULL_PATH
    instance = host.started[0].split("@")[1].removesuffix(".service")
    assert instance.startswith(QUOTE + ".")
    assert host.started == [
        f"payout-usdt-verify@{instance}.service",
        f"payout-usdt-sign@{instance}.service",
    ]
    assert host.stopped == host.started
    run_dir = host.dirs[0]
    assert run_dir.startswith("/run/payout/usdt-")
    assert host.files[f"{run_dir}/envelope.json"] == WIRE.encode()
    copied = ("reservation", "binding", "request", "evidence")
    assert sorted(p.name for p in config.input_dir.iterdir()) == sorted(
        f"{instance}.{name}.json" for name in copied
    )
    assert host.bodies["prepare"] == [
        {"quote_id": QUOTE, "worker_id": WORKER, "expected_usdt_raw": AMOUNT}
    ]
    assert host.bodies["dispatch"] == [{"expected_usdt_raw": AMOUNT}]
    assert host.bodies["reconcile"][0] == {"quote_id": QUOTE}


def test_each_run_uses_fresh_names(run, host):
    run()
    host.calls.clear()
    run()
    assert len(set(host.dirs)) == 2
    assert len(set(host.started)) == 4


def test_input_files_stay_group_readable_under_a_strict_umask(run, config):
    previous = os.umask(0o077)
    try:
        run()
    finally:
        os.umask(previous)
    modes = {stat.S_IMODE(p.stat().st_mode) for p in config.input_dir.iterdir()}
    assert modes == {0o640}


@pytest.mark.parametrize(
    ("name", "answer", "verdict", "step"),
    [
        ("prepare", "rpc_unverified", "rpc_unverified", "prepare"),
        ("prepare", ExecutorError(), "step_failed", "prepare"),
        ("fetch", ExecutorError(), "step_failed", "copy"),
        ("fetch", OSError(), "step_failed", "copy"),
        ("verify", 1, "verification_failed", "verify"),
        ("verify", 10, "verification_failed", "verify"),
        ("verify", ExecutorError(), "step_failed", "verify"),
        ("sign", 12, "signing_failed", "sign"),
        ("sign", ExecutorError(), "step_failed", "sign"),
        ("put", ExecutorError(), "step_failed", "envelope"),
    ],
)
def test_refusal_before_dispatch_revokes(run, host, name, answer, verdict, step):
    host.script[name] = [answer]
    assert run() == (1, {"verdict": verdict, "step": step})
    assert host.calls.count("revoke") == 1
    assert host.calls[-2:] == ["revoke", "remove"]
    assert "dispatch" not in host.calls
    assert set(host.started) <= set(host.stopped)


def test_a_replayed_signature_is_accepted(run, host):
    host.script["sign"] = [10]
    assert run()[0] == 0


@pytest.mark.parametrize("answer", ["ledger_unavailable", ExecutorError()])
def test_failed_revoke_is_reported_on_stderr(config, host, clock, capsys, answer):
    host.script |= {"verify": [1], "revoke": [answer]}
    Pilot(config, host, clock, clock.sleep).run(QUOTE, AMOUNT)
    out = capsys.readouterr()
    assert json.loads(out.out)["verdict"] == "verification_failed"
    assert json.loads(out.err)["alert"] == "revoke_failed"


def test_failed_unit_stop_is_reported(config, host, clock, capsys):
    host.stop_ok = False
    Pilot(config, host, clock, clock.sleep).run(QUOTE, AMOUNT)
    assert "unit_stop_failed" in capsys.readouterr().err


@pytest.mark.parametrize(
    "answer", [ExecutorError(), OSError(), "reconcile_required", "pending", "made_up_word"]
)
def test_any_dispatch_answer_only_reconciles(run, host, answer):
    host.script["dispatch"] = [answer]
    assert run() == (0, {"verdict": "settled", "step": "reconcile"})
    assert "revoke" not in host.calls
    assert host.calls.count("prepare") == host.calls.count("dispatch") == 1
    assert host.calls[host.calls.index("dispatch") + 1 :] == ["reconcile", "remove"]


def test_reconcile_waits_until_the_limit(run, host, clock):
    host.script["reconcile"] = ["absent"] + ["not_finalized"] * 20
    assert run() == (1, {"verdict": "not_finalized", "step": "reconcile"})
    assert clock.sleeps == [5, 5, 5, 5]
    assert "revoke" not in host.calls and "expire" not in host.calls


def test_reconcile_survives_a_lost_answer_and_stops_on_failed(run, host):
    host.script["reconcile"] = ["absent", ExecutorError(), "failed"]
    assert run() == (1, {"verdict": "failed", "step": "reconcile"})
    assert host.calls.count("prepare") == 1


def test_settled_reward_starts_nothing(run, host):
    host.script["reconcile"] = ["settled"]
    assert run() == (0, {"verdict": "settled", "step": "check"})
    assert host.calls == ["reconcile"]


@pytest.mark.parametrize("word", ["absent", "failed", "expired"])
def test_closed_or_missing_attempt_allows_a_new_one(run, host, word):
    host.script["reconcile"] = [word]
    assert run()[0] == 0
    assert "expire" not in host.calls and host.calls.count("prepare") == 1


@pytest.mark.parametrize("word", ["not_sent", "not_finalized", "storage_error"])
def test_open_attempt_is_expired_before_a_new_one(run, host, word):
    host.script["reconcile"] = [word]
    assert run()[0] == 0
    assert host.calls[:3] == ["reconcile", "expire", "mkdir"]
    assert host.bodies["expire"] == [{"quote_id": QUOTE, "expected_usdt_raw": AMOUNT}]


@pytest.mark.parametrize(
    ("word", "code"),
    [("not_expired", 1), ("signature_found", 1), ("failed", 1), ("absent", 1), ("settled", 0)],
)
def test_unexpired_attempt_blocks_prepare(run, host, word, code):
    host.script |= {"reconcile": ["not_sent"], "expire": [word]}
    assert run() == (code, {"verdict": word, "step": "expire"})
    assert host.calls == ["reconcile", "expire"]


@pytest.mark.parametrize("name", ["reconcile", "expire"])
def test_unreadable_state_stops_the_run(run, host, name):
    host.script |= {"reconcile": ["not_sent"]} | {name: [ExecutorError()]}
    code, line = run()
    assert (code, line["verdict"]) == (1, "step_failed")
    assert "prepare" not in host.calls and "revoke" not in host.calls


@pytest.mark.parametrize("when", ["verify", "put"])
def test_pause_during_the_run_stops_before_signing_or_sending(run, host, config, when):
    host.hook = lambda name: name == when and config.pause_path.touch()
    step = "sign" if when == "verify" else "dispatch"
    assert run() == (1, {"verdict": "paused", "step": step})
    assert ("sign" in host.calls) is (when == "put")
    assert "dispatch" not in host.calls and host.calls[-2:] == ["revoke", "remove"]


def test_pause_file_means_no_action(run, host, config):
    config.pause_path.touch()
    assert run() == (1, {"verdict": "paused", "step": "start"})
    assert host.calls == []


def test_busy_lock_means_no_action(run, host, config):
    with open(config.lock_path, "w") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX)
        assert run() == (1, {"verdict": "busy", "step": "start"})
    assert host.calls == []


@pytest.mark.parametrize(
    ("quote", "amount"),
    [
        ("not-a-uuid", AMOUNT),
        (QUOTE.replace("-", ""), AMOUNT),
        (QUOTE, "0"),
        (QUOTE, "007"),
        (QUOTE, "1.5"),
        (QUOTE, "-1"),
        (QUOTE, str(2**64)),
    ],
)
def test_bad_arguments_never_reach_the_backend(run, host, quote, amount):
    assert run(quote, amount) == (1, {"verdict": "invalid_input", "step": "start"})
    assert host.calls == []


@pytest.mark.parametrize(
    ("name", "mode"), [("in", 0o2770), ("in", 0o750), ("out", 0o2777), ("out", 0o2750)]
)
def test_unsafe_directory_mode_is_refused(run, host, config, name, mode):
    (config.input_dir.parent / name).chmod(mode)
    assert run() == (1, {"verdict": "unsafe_directory", "step": "start"})
    assert host.calls == []


def test_symlinked_or_foreign_directory_is_refused(run, host, config, monkeypatch):
    monkeypatch.setattr(os, "geteuid", lambda: config.input_dir.stat().st_uid + 1)
    assert run()[1]["verdict"] == "unsafe_directory"
    monkeypatch.undo()
    real = config.input_dir.with_name("real")
    config.input_dir.rename(real)
    config.input_dir.symlink_to(real)
    assert run()[1]["verdict"] == "unsafe_directory"
    assert host.calls == []


@pytest.mark.parametrize("name", [None, "prepare", "verify", "sign", "dispatch"])
def test_output_never_carries_wallet_amount_or_bytes(config, host, clock, capsys, name):
    if name:
        host.script[name] = [ExecutorError(f"{WALLET} {AMOUNT} {WIRE}")]
    Pilot(config, host, clock, clock.sleep).run(QUOTE, AMOUNT)
    captured = capsys.readouterr()
    for secret in (WALLET, AMOUNT, WIRE):
        assert secret not in captured.out + captured.err


@pytest.fixture
def config_file(config: PilotConfig, tmp_path: Path):
    def write(**extra) -> Path:
        body = {
            "container": "backend",
            "worker_id": WORKER,
            "input_dir": str(config.input_dir),
            "output_dir": str(config.output_dir),
            "pause_path": str(config.pause_path),
            "lock_path": str(config.lock_path),
        } | extra
        path = tmp_path / "pilot.json"
        path.write_text(json.dumps(body))
        return path

    return write


def test_config_defaults(config_file, config):
    loaded = load_pilot_config(config_file())
    assert loaded.input_dir == config.input_dir
    assert (loaded.reconcile_wait_seconds, loaded.reconcile_interval_seconds) == (180, 5)


@pytest.mark.parametrize(
    "extra",
    [
        {"surprise": 1},
        {"worker_id": "x"},
        {"container": ""},
        {"container": 7},
        {"step_timeout_seconds": 0},
        {"reconcile_wait_seconds": 0},
        {"reconcile_interval_seconds": 0},
        {"container_python": "python; rm"},
        {"container_request_dir": "relative"},
    ],
)
def test_config_fails_closed(config_file, extra):
    with pytest.raises(ConfigError):
        load_pilot_config(config_file(**extra))


@pytest.mark.parametrize("args", [["pilot"], ["pilot", "a", "b"], ["pilot", "a", "b", "c", "d"]])
def test_cli_wrong_argument_count(args, capsys):
    assert cli.main(args) == 2
    assert "usage" in capsys.readouterr().err


def test_cli_reports_a_broken_config(tmp_path, capsys):
    assert cli.main(["pilot", str(tmp_path / "none.toml"), QUOTE, AMOUNT]) == 1
    assert json.loads(capsys.readouterr().out) == {"verdict": "config_error", "step": "start"}


def test_cli_runs_the_pilot(config_file, config, host, monkeypatch, capsys):
    config.pause_path.touch()
    monkeypatch.setattr("payout_orchestrator.pilot.DockerExecutor", lambda *a: host)
    assert cli.main(["pilot", str(config_file()), QUOTE, AMOUNT]) == 1
    assert json.loads(capsys.readouterr().out)["verdict"] == "paused"


def test_failed_mkdir_neither_prepares_nor_revokes(config, host, clock, capsys):
    host.script["mkdir"] = [ExecutorError()]
    assert Pilot(config, host, clock, clock.sleep).run(QUOTE, AMOUNT) == 1
    out = capsys.readouterr()
    assert json.loads(out.out) == {"verdict": "step_failed", "step": "prepare"}
    assert "revoke" not in host.calls and "prepare" not in host.calls
    assert out.err == ""


@pytest.mark.parametrize(
    ("prepare", "alerted"),
    [
        (ExecutorError(), True),
        ("storage_error", True),
        ("internal_error", True),
        ("ledger_unavailable", True),
        ("rpc_unverified", False),
    ],
)
def test_no_request_is_trusted_only_after_a_known_prepare_outcome(
    config, host, clock, capsys, prepare, alerted
):
    host.script |= {"prepare": [prepare], "revoke": ["no_request"]}
    Pilot(config, host, clock, clock.sleep).run(QUOTE, AMOUNT)
    assert ("revoke_failed" in capsys.readouterr().err) is alerted
    assert host.removed == []


def test_old_instances_are_cleared_before_the_first_backend_call(run, host):
    host.hook = lambda name: name == "reconcile" and host.units.append(("seen", name))
    run()
    verify, sign = "payout-usdt-verify@*.service", "payout-usdt-sign@*.service"
    assert host.units[:5] == [
        ("stop", verify),
        ("reset", verify),
        ("stop", sign),
        ("reset", sign),
        ("seen", "reconcile"),
    ]


def test_busy_lock_leaves_the_other_run_alone(run, host, config):
    with open(config.lock_path, "w") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX)
        run()
    assert host.units == []


@pytest.mark.parametrize("failing", ["stop_ok", "reset_ok"])
def test_failed_cleanup_of_old_instances_does_not_block_reconcile(
    config, host, clock, capsys, failing
):
    setattr(host, failing, False)
    host.script["reconcile"] = ["settled"]
    assert Pilot(config, host, clock, clock.sleep).run(QUOTE, AMOUNT) == 0
    assert "unit_cleanup_failed" in capsys.readouterr().err


def test_dispatch_outlives_the_backend_resend_window(run, host, config):
    run()
    assert host.timeouts["dispatch"] == 150 > config.step_timeout_seconds
    assert host.timeouts["prepare"] is None


@pytest.mark.parametrize("final", ["settled", "failed"])
def test_final_outcome_removes_the_container_directory(run, host, final):
    host.script["reconcile"] = ["absent", final]
    run()
    assert host.removed == host.dirs


@pytest.mark.parametrize(
    ("name", "answers"),
    [("reconcile", ["absent"] + ["not_finalized"] * 20), ("revoke", ["ledger_unavailable"])],
)
def test_unknown_outcome_keeps_the_container_directory(run, host, name, answers):
    host.script[name] = answers
    if name == "revoke":
        host.script["verify"] = [1]
    run()
    assert host.removed == []


@pytest.mark.parametrize(("sign", "code"), [(0, 0), (12, 1)])
def test_failed_removal_keeps_the_verdict(config, host, clock, capsys, sign, code):
    host.script |= {"sign": [sign], "remove": [ExecutorError()]}
    assert Pilot(config, host, clock, clock.sleep).run(QUOTE, AMOUNT) == code
    out = capsys.readouterr()
    assert json.loads(out.out)["verdict"] == ("settled" if code == 0 else "signing_failed")
    assert "cleanup_failed" in out.err
