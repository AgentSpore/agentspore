import json
import subprocess

import pytest

from service_ready import check

DAY = 86400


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
OLD = (0, "404\n")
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


def test_404_is_neither_a_failure_nor_a_recovery(run):
    for answer in (OLD, OLD, OLD, OLD, DOWN, DOWN, OLD, DOWN, DOWN):
        assert run(answer)[1] == []
    assert run(DOWN)[1] == [not_ready()]
    assert run(OLD)[1] == []
    assert run(OK)[1] == [ready_again()]


@pytest.mark.parametrize(
    "content",
    [
        "{broken",
        "[1]",
        '{"one": 5}',
        '{"one": {"failures": "2", "alerted_at": "x"}}',
        '{"one": {"failures": true, "alerted_at": true}}',
        "[" * 100000,
        "\udcff",
    ],
)
def test_corrupt_state_is_a_fresh_start(run, tmp_path, content):
    (tmp_path / "state.json").write_bytes(content.encode(errors="surrogateescape"))
    assert run(DOWN)[:2] == (0, [])
    assert run(DOWN)[1] == []
    assert run(DOWN)[1] == [not_ready()]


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
    assert "http://127.0.0.1:8000/ready" in argv[5]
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
