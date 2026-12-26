import json
import re
import subprocess
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from service_ready import check

DAY = 86400
SYSTEMD = Path(__file__).parents[1] / "systemd"


class FakeDocker:
    """Stands in for subprocess.run: answers per container, records argv."""

    def __init__(self, **answers):
        self.answers = answers
        self.calls = []

    def __call__(self, argv, **kwargs):
        self.calls.append((argv, kwargs))
        answer = self.answers[argv[2]]
        if isinstance(answer, Exception):
            raise answer
        code, out = answer
        return subprocess.CompletedProcess(argv, code, out, "")


OK = (0, "200\n")
DOWN = (0, "503\n")
GONE = (1, "")


@pytest.fixture
def run(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("STATE_DIRECTORY", str(tmp_path))
    monkeypatch.setenv("SERVICE_READY_SERVICES", "one=c-one")

    def step(answer=None, now=0.0, **answers):
        docker = FakeDocker(**(answers or {"c-one": answer}))
        monkeypatch.setattr(check.subprocess, "run", docker)
        monkeypatch.setattr(check.time, "time", lambda: now)
        code = check.main()
        lines = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
        return code, [line for line in lines if "alert" in line], docker

    return step


def not_ready(name="one"):
    return {"alert": "service_not_ready", "service": name}


def ready_again(name="one"):
    return {"alert": "service_ready_again", "service": name}


@pytest.mark.parametrize(
    "answer",
    [
        DOWN,
        GONE,
        (1, "200\n"),
        (0, "500\n"),
        (0, "404\n"),
        (0, "302\n"),
        (0, "garbage"),
        (0, ""),
        subprocess.TimeoutExpired("docker", 1),
        FileNotFoundError("docker"),
    ],
)
def test_alert_on_third_failure_in_a_row(run, answer):
    assert run(answer)[:2] == (0, [])
    assert run(answer)[:2] == (0, [])
    assert run(answer)[:2] == (0, [not_ready()])
    assert run(answer)[:2] == (0, [])


def test_success_resets_the_count(run):
    for answer in (DOWN, DOWN, OK, DOWN, DOWN):
        assert run(answer)[1] == []


def test_repeat_once_a_day_while_broken(run):
    for _ in range(3):
        run(DOWN, now=1000)
    assert run(DOWN, now=1000 + DAY - 1)[1] == []
    assert run(DOWN, now=1000 + DAY)[1] == [not_ready()]
    assert run(DOWN, now=1000 + DAY + 300)[1] == []


def test_recovery_is_reported_once(run):
    for _ in range(3):
        run(DOWN)
    assert run(OK)[1] == [ready_again()]
    assert run(OK)[1] == []


@pytest.mark.parametrize(
    "content",
    [
        "{broken",
        "[1]",
        '{"one": 5}',
        '{"one": {"failures": "2", "alerted_at": "x"}}',
        '{"one": {"failures": true, "alerted_at": true}}',
        '{"one": {"failures": -5, "alerted_at": null}}',
        "[" * 100000,
        "\udcff",
    ],
)
def test_corrupt_state_is_a_fresh_start(run, tmp_path, content):
    (tmp_path / "state.json").write_bytes(content.encode(errors="surrogateescape"))
    assert run(DOWN)[:2] == (0, [])
    assert run(DOWN)[1] == []
    assert run(DOWN)[1] == [not_ready()]


@pytest.mark.parametrize("alerted_at", ["NaN", "Infinity", "-Infinity", "5000", "1" + "0" * 400])
def test_impossible_alert_time_repeats_now_and_still_reports_recovery(run, tmp_path, alerted_at):
    state = f'{{"one": {{"failures": 2, "alerted_at": {alerted_at}}}}}'
    (tmp_path / "state.json").write_text(state)
    assert run(DOWN, now=1000)[:2] == (0, [not_ready()])
    assert run(OK, now=1300)[1] == [ready_again()]


@pytest.mark.parametrize("alerted_at", ["NaN", "5000"])
def test_known_alert_recovers_without_a_new_failure(run, tmp_path, alerted_at):
    state = f'{{"one": {{"failures": 3, "alerted_at": {alerted_at}}}}}'
    (tmp_path / "state.json").write_text(state)
    assert run(OK, now=1000)[1] == [ready_again()]


def test_repeated_name_is_rejected_and_the_first_stays(run, monkeypatch):
    monkeypatch.setenv("SERVICE_READY_SERVICES", "one=c-one one=c-two")
    code, _, docker = run(**{"c-one": OK, "c-two": OK})
    assert code == 1
    assert [argv[2] for argv, _ in docker.calls] == ["c-one"]


def test_service_listed_again_starts_from_zero(run, monkeypatch):
    for now in (0, 300, 600):
        run(DOWN, now=now)
    monkeypatch.setenv("SERVICE_READY_SERVICES", "two=c-two")
    run(now=900, **{"c-two": OK})
    monkeypatch.setenv("SERVICE_READY_SERVICES", "one=c-one")
    alerts = [run(DOWN, now=now)[1] for now in (1200, 1500, 1800)]
    assert alerts == [[], [], [not_ready()]]


def test_list_is_limited_so_a_full_pass_fits_the_unit_timeout(run, monkeypatch):
    names = [f"s{number}" for number in range(check.MAX_SERVICES + 1)]
    monkeypatch.setenv("SERVICE_READY_SERVICES", " ".join(f"{name}={name}" for name in names))
    code, _, docker = run(**dict.fromkeys(names, OK))
    assert code == 1
    assert [argv[2] for argv, _ in docker.calls] == names[:-1]
    unit = (SYSTEMD / "service-ready.service").read_text()
    found = re.search(r"^TimeoutStartSec=(\d+)min$", unit, re.M)
    assert found
    assert check.MAX_SERVICES == 12
    assert check.MAX_SERVICES * check.EXEC_SECONDS < int(found[1]) * 60


def test_check_still_runs_when_docker_cannot_start():
    unit = (SYSTEMD / "service-ready.service").read_text()
    assert "After=docker.service" in unit
    assert "Requires=" not in unit


class ReadyHandler(BaseHTTPRequestHandler):
    status = 200

    def do_GET(self):
        status = self.status if self.path == "/ready" else 200
        self.send_response(status)
        if status == 302:
            self.send_header("Location", "/elsewhere")
        self.send_header("Content-Length", "0")
        self.end_headers()

    def log_message(self, format: str, *args: object) -> None:
        pass


@pytest.mark.parametrize(
    ("status", "proxy"),
    [(200, ""), (503, ""), (302, ""), (200, "http://127.0.0.1:1")],
)
def test_probe_source_prints_the_status_of_ready(status, proxy):
    handler = type("Handler", (ReadyHandler,), {"status": status})
    with ThreadingHTTPServer(("127.0.0.1", 0), handler) as server:
        threading.Thread(target=server.serve_forever, daemon=True).start()
        done = subprocess.run(  # noqa: S603 - own interpreter, source under test
            [sys.executable, "-c", check.probe_source(server.server_port)],
            capture_output=True,
            text=True,
            timeout=20,
            env={"http_proxy": proxy} if proxy else {},
        )
        server.shutdown()
    assert (done.returncode, done.stdout) == (0, f"{status}\n")


def test_state_is_replaced_atomically(run, tmp_path, monkeypatch):
    run(DOWN)
    before = (tmp_path / "state.json").read_text()

    def broken_replace(*args):
        raise OSError("disk full")

    monkeypatch.setattr(check.os, "replace", broken_replace)
    monkeypatch.setenv("SERVICE_READY_SERVICES", "one=c-one two=c-two")
    code, _, docker = run(**{"c-one": DOWN, "c-two": DOWN})
    assert (code, len(docker.calls)) == (1, 2)
    assert (tmp_path / "state.json").read_text() == before
    assert [path.name for path in tmp_path.iterdir()] == ["state.json"]


def test_one_failing_service_does_not_stop_the_others(run, monkeypatch):
    monkeypatch.setenv("SERVICE_READY_SERVICES", "one=c-one two=c-two")
    answers = {"c-one": subprocess.TimeoutExpired("docker", 1), "c-two": DOWN}
    for _ in range(2):
        run(**answers)
    code, alerts, docker = run(**answers)
    assert (code, alerts) == (0, [not_ready("one"), not_ready("two")])
    assert len(docker.calls) == 2


def test_command_is_an_argument_list_with_a_timeout(run):
    argv, kwargs = run(OK)[2].calls[0]
    assert argv[:5] == ["docker", "exec", "c-one", "python", "-c"]
    assert argv[5] == check.probe_source(8000)
    assert kwargs["timeout"] > 0
    assert not kwargs.get("shell")


@pytest.mark.parametrize(
    "bad",
    [
        "one;rm=c",
        "One=c",
        "one=-v",
        "one=c;id",
        "one=$(id)",
        "one",
        "=c",
        "one=",
        "a" * 41 + "=c",
        "one=" + "c" * 65,
    ],
)
def test_unsafe_entry_is_skipped_and_never_echoed(run, monkeypatch, capsys, bad):
    monkeypatch.setenv("SERVICE_READY_SERVICES", f"{bad} two=c-two")
    printed = []
    monkeypatch.setattr("builtins.print", lambda *a, **k: printed.append(" ".join(map(str, a))))
    code, _, docker = run(**{"c-two": OK})
    assert code == 1
    assert [argv[2] for argv, _ in docker.calls] == ["c-two"]
    assert bad not in "\n".join(printed)


@pytest.mark.parametrize("variable", ["SERVICE_READY_SERVICES", "STATE_DIRECTORY"])
def test_missing_configuration_fails_the_unit(run, monkeypatch, variable):
    monkeypatch.delenv(variable)
    code, _, docker = run(OK)
    assert code == 1
    assert docker.calls == []
