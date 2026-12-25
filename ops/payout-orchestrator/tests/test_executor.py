import json
import os
import stat
import subprocess

import pytest

from payout_orchestrator.config import ConfigError, load_config
from payout_orchestrator.executor import DockerExecutor, ExecutorError, parse_verdict, write_private


class Runner:
    def __init__(self, outputs):
        self.outputs = list(outputs)
        self.argv = []
        self.stdin = []

    def __call__(self, argv, **kwargs):
        self.argv.append(argv)
        self.stdin.append(kwargs.get("input"))
        out, code = self.outputs.pop(0)
        return subprocess.CompletedProcess(argv, code, stdout=out, stderr=b"")


@pytest.fixture
def runner(monkeypatch):
    fake = Runner([])
    monkeypatch.setattr(subprocess, "run", fake)
    return fake


def test_cli_runs_docker_exec_and_branches_on_json_not_exit_code(runner):
    runner.outputs = [(b'{"verdict": "claimed", "epoch": 3}\n', 9)]
    result = DockerExecutor("c1", 5, "/py/python").cli("payout_delivery", ["claim"], '{"a": 1}')
    assert result["verdict"] == "claimed"
    assert runner.argv[0] == [
        "docker",
        "exec",
        "-i",
        "c1",
        "/py/python",
        "-m",
        "app.cli.payout_delivery",
        "claim",
    ]
    assert runner.stdin[0] == b'{"a": 1}'


@pytest.mark.parametrize(
    "raw", [b"", b"not json", b'{"verdict": "a b"}', b'{"verdict": "x://u:p@h"}']
)
def test_parse_verdict_rejects_unsafe_output(raw):
    with pytest.raises(ExecutorError):
        parse_verdict(raw)


def show(code="1", status="13", result="exit-code"):
    return f"ExecMainCode={code}\nExecMainStatus={status}\nResult={result}\n".encode()


def test_sign_reads_exec_main_status(runner):
    runner.outputs = [(b"", 1), (show(), 0)]
    assert DockerExecutor("c1", 5, "/py/python").sign("abc.2") == 13
    assert runner.argv[0] == ["systemctl", "start", "payout-signer@abc.2.service"]
    assert runner.argv[1][:2] == ["systemctl", "show"]
    assert runner.argv[1][3] == "ExecMainCode,ExecMainStatus,Result"


@pytest.mark.parametrize(
    "out",
    [
        show(code="0", status="0", result="success"),  # unit never ran
        show(code="2", status="9"),  # killed by a signal: status is a signal number
        show(result="timeout"),
        show(status="x"),
        b"",
    ],
)
def test_sign_status_untrusted_unless_normal_exit(runner, out):
    runner.outputs = [(b"", 1), (out, 0)]
    with pytest.raises(ExecutorError):
        DockerExecutor("c1", 5, "/py/python").sign("abc.2")


def test_handoff_file_mode_is_0640(tmp_path):
    previous = os.umask(0)
    try:
        write_private(tmp_path / "f", b"x")
    finally:
        os.umask(previous)
    assert stat.S_IMODE((tmp_path / "f").stat().st_mode) == 0o640


def test_timeout_becomes_executor_error(monkeypatch):
    def boom(*a, **k):
        raise subprocess.TimeoutExpired("x", 1)

    monkeypatch.setattr(subprocess, "run", boom)
    with pytest.raises(ExecutorError):
        DockerExecutor("c1", 1, "/py/python").cli("payout_delivery", ["pending"], "")


def test_load_config_toml_and_unknown_keys(tmp_path):
    path = tmp_path / "c.toml"
    base = (
        'container = "backend-placeholder"\nworker_id = "w"\nhandoff_dir = "/h"\n'
        'journal_path = "/j"\npause_path = "/p"\nper_tick = 3\n'
    )
    path.write_text(base)
    assert load_config(path).per_tick == 3
    path.write_text(base + "extra = 1\n")
    with pytest.raises(ConfigError):
        load_config(path)
    path.write_text(base.replace("per_tick = 3\n", ""))
    with pytest.raises(ConfigError):
        load_config(path)


@pytest.mark.parametrize(
    ("out", "expected"),
    [
        (b'{"verdict": "found", "height": 77}', 77),
        (b'{"verdict": "unavailable", "height": 77}', None),
        (b'{"verdict": "found", "height": true}', None),
        (b'{"verdict": "found"}', None),
        (b"garbage", None),
    ],
)
def test_block_height_contract(runner, out, expected):
    runner.outputs = [(out, 0)]
    assert DockerExecutor("c1", 5, "/py/python").block_height() == expected
    assert runner.argv[0][-2:] == ["app.cli.payout_delivery", "block-height"]
    assert runner.stdin[0] == b"{}"


def test_stop_issues_systemctl_stop_and_reports_success(runner):
    runner.outputs = [(b"", 0)]
    assert DockerExecutor("c1", 5, "/py/python").stop("abc.2") is True
    assert runner.argv[0] == ["systemctl", "stop", "payout-signer@abc.2.service"]


@pytest.mark.parametrize("outputs", [[(b"", 1)], [(b"", 5)]])
def test_stop_failure_reported_not_raised(runner, outputs):
    runner.outputs = outputs
    assert DockerExecutor("c1", 5, "/py/python").stop("abc.2") is False


def test_stop_timeout_reported_not_raised(monkeypatch):
    def boom(argv, **kwargs):
        raise subprocess.TimeoutExpired(argv, 1)

    monkeypatch.setattr(subprocess, "run", boom)
    assert DockerExecutor("c1", 1, "/py/python").stop("abc.2") is False


@pytest.fixture
def base_toml(tmp_path):
    path = tmp_path / "c.toml"
    body = (
        'container = "backend-placeholder"\nworker_id = "w"\nhandoff_dir = "/h"\n'
        'journal_path = "/j"\npause_path = "/p"\nper_tick = 3\n'
    )
    return path, body


def test_container_python_defaults_to_app_venv(base_toml):
    path, body = base_toml
    path.write_text(body)
    assert load_config(path).container_python == "/app/.venv/bin/python"


def test_container_python_accepts_absolute_path(base_toml):
    path, body = base_toml
    path.write_text(body + 'container_python = "/opt/py/bin/python"\n')
    assert load_config(path).container_python == "/opt/py/bin/python"


@pytest.mark.parametrize(
    "value", [5, ["/x"], "python", "bin/python", "", "/py/python -c x", "/py/\npython"]
)
def test_container_python_must_be_absolute_plain_path(base_toml, value):
    path, body = base_toml
    path.write_text(body + f"container_python = {json.dumps(value)}\n")
    with pytest.raises(ConfigError):
        load_config(path)


def test_pilot_container_steps_use_fixed_argv(tmp_path, monkeypatch):
    seen = []

    def fake_run(argv, **kwargs):
        seen.append((argv, kwargs.get("input")))
        return subprocess.CompletedProcess(argv, 0, b"", b"")

    monkeypatch.setattr(subprocess, "run", fake_run)
    executor = DockerExecutor("backend", 5, "/app/.venv/bin/python")
    source = tmp_path / "signed.json"
    source.write_bytes(b"{}")
    executor.mkdir("/run/payout/usdt-a")
    executor.put(source, "/run/payout/usdt-a/envelope.json")
    prefix = ["docker", "exec", "-i", "backend"]
    assert seen[0][0] == [*prefix, "mkdir", "-m", "700", "/run/payout/usdt-a"]
    script = 'umask 077 && cat > "$1"'
    target = "/run/payout/usdt-a/envelope.json"
    assert seen[1] == ([*prefix, "sh", "-c", script, "sh", target], b"{}")


@pytest.mark.parametrize("step", ["mkdir", "put"])
def test_pilot_container_step_failure_raises(tmp_path, monkeypatch, step):
    monkeypatch.setattr(
        subprocess, "run", lambda argv, **kw: subprocess.CompletedProcess(argv, 1, b"", b"")
    )
    executor = DockerExecutor("backend", 5, "/app/.venv/bin/python")
    (tmp_path / "f").write_bytes(b"x")
    with pytest.raises(ExecutorError):
        if step == "mkdir":
            executor.mkdir("/run/payout/x")
        else:
            executor.put(tmp_path / "f", "/run/payout/x")


def test_run_unit_and_stop_unit_take_a_full_unit_name(monkeypatch):
    seen = []

    def fake_run(argv, **kwargs):
        seen.append(argv)
        shown = b"ExecMainCode=1\nExecMainStatus=10\nResult=exit-code\n"
        return subprocess.CompletedProcess(argv, 0, shown, b"")

    monkeypatch.setattr(subprocess, "run", fake_run)
    executor = DockerExecutor("backend", 5, "/app/.venv/bin/python")
    assert executor.run_unit("payout-usdt-sign@a.b.service") == 10
    assert executor.stop_unit("payout-usdt-sign@a.b.service") is True
    assert seen[0] == ["systemctl", "start", "payout-usdt-sign@a.b.service"]
    assert seen[-1] == ["systemctl", "stop", "payout-usdt-sign@a.b.service"]


@pytest.fixture
def docker(monkeypatch):
    seen = []

    def fake_run(argv, **kwargs):
        seen.append((argv, kwargs.get("input"), kwargs.get("timeout")))
        return subprocess.CompletedProcess(argv, 0, b'{"verdict": "ready"}', b"")

    monkeypatch.setattr(subprocess, "run", fake_run)
    return DockerExecutor("backend", 5, "/app/.venv/bin/python"), seen


@pytest.mark.parametrize("kind", ["symlink", "fifo", "hardlink", "oversize", "missing"])
def test_put_refuses_anything_but_a_small_private_file(tmp_path, docker, kind):
    executor, seen = docker
    source, other = tmp_path / "signed.json", tmp_path / "other"
    other.write_bytes(b"{}")
    if kind == "symlink":
        source.symlink_to(other)
    elif kind == "fifo":
        os.mkfifo(source)
    elif kind == "hardlink":
        os.link(other, source)
    elif kind == "oversize":
        source.write_bytes(b"x" * 8193)
    with pytest.raises(ExecutorError):
        executor.put(source, "/run/payout/x")
    assert seen == []


def test_put_accepts_a_file_at_the_limit(tmp_path, docker):
    executor, seen = docker
    (tmp_path / "f").write_bytes(b"x" * 8192)
    executor.put(tmp_path / "f", "/run/payout/x")
    assert seen[0][1] == b"x" * 8192


def test_cli_timeout_can_be_longer_for_one_call(docker):
    executor, seen = docker
    executor.cli("reward_settlement", ["dispatch"], "{}", timeout=120)
    executor.cli("reward_settlement", ["revoke"], "{}")
    assert [row[2] for row in seen] == [120, 5]


def test_reset_unit_and_remove_dir_argv(docker):
    executor, seen = docker
    assert executor.reset_unit("payout-usdt-sign@*.service") is True
    executor.remove_dir("/run/payout/usdt-a")
    assert seen[0][0] == ["systemctl", "reset-failed", "payout-usdt-sign@*.service"]
    assert seen[1][0] == [
        "docker",
        "exec",
        "-i",
        "backend",
        "rm",
        "-rf",
        "--",
        "/run/payout/usdt-a",
    ]


@pytest.mark.parametrize("error", [OSError(), subprocess.TimeoutExpired("x", 1)])
def test_reset_unit_reports_failure_without_raising(monkeypatch, error):
    def fail(argv, **kwargs):
        raise error

    monkeypatch.setattr(subprocess, "run", fail)
    assert DockerExecutor("backend", 5, "py").reset_unit("x") is False


def test_failed_remove_dir_raises(monkeypatch):
    monkeypatch.setattr(
        subprocess, "run", lambda argv, **kw: subprocess.CompletedProcess(argv, 1, b"", b"")
    )
    with pytest.raises(ExecutorError):
        DockerExecutor("backend", 5, "py").remove_dir("/run/payout/x")
