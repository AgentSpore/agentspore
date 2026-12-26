"""One pass over the listed services: ask each container for /ready and print alert lines.

Stdout goes to the journal, where payout-alerts picks up the JSON lines that carry `alert`.
"""

import json
import os
import re
import subprocess
import sys
import tempfile
import time
from pathlib import Path

SERVICES_ENV = "SERVICE_READY_SERVICES"  # space separated `name=container`
NAME = re.compile(r"[a-z0-9][a-z0-9-]{0,39}")
CONTAINER = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,63}")
FAILURES_TO_ALERT = 3
REPEAT_SECONDS = 86400
PROBE_SECONDS = 15
EXEC_SECONDS = 20
# Runs inside the service container and prints the HTTP status of /ready.
PROBE = f"""
import urllib.error, urllib.request
try:
    print(urllib.request.urlopen("http://127.0.0.1:8000/ready", timeout={PROBE_SECONDS}).status)
except urllib.error.HTTPError as error:
    print(error.code)
"""


def emit(**fields: str) -> None:
    print(json.dumps(fields), flush=True)


def parse_services(value: str) -> tuple[dict[str, str], int]:
    """Safe `name=container` pairs and the number of rejected entries."""
    services, rejected = {}, 0
    for entry in value.split():
        name, _, container = entry.partition("=")
        if NAME.fullmatch(name) and CONTAINER.fullmatch(container):
            services[name] = container
        else:
            rejected += 1
    return services, rejected


def probe(container: str) -> str:
    """HTTP status of /ready as text, or an empty string when the container gave none."""
    argv = ["docker", "exec", container, "python", "-c", PROBE]
    try:
        done = subprocess.run(argv, capture_output=True, text=True, timeout=EXEC_SECONDS)  # noqa: S603 - fixed argv, no shell, names checked by NAME and CONTAINER
    except (OSError, subprocess.SubprocessError, UnicodeError):
        return ""
    return done.stdout.strip() if done.returncode == 0 else ""


def load_state(path: Path) -> dict:
    try:
        state = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, RecursionError):
        return {}
    return state if isinstance(state, dict) else {}


def save_state(path: Path, state: dict) -> None:
    handle, temporary = tempfile.mkstemp(dir=path.parent, prefix=".state-")
    try:
        with os.fdopen(handle, "w", encoding="utf-8") as file:
            json.dump(state, file)
        os.replace(temporary, path)
    finally:
        Path(temporary).unlink(missing_ok=True)


def advance(name: str, status: str, record: object, now: float) -> dict:
    """The next counters of one service; prints the alert line when one is due."""
    record = record if isinstance(record, dict) else {}
    failures, alerted_at = record.get("failures"), record.get("alerted_at")
    failures = failures if type(failures) is int else 0
    alerted_at = alerted_at if type(alerted_at) in (int, float) else None
    if status == "200":
        if alerted_at is not None:
            emit(alert="service_ready_again", service=name)
        return {"failures": 0, "alerted_at": None}
    if status == "404":
        # An image without the endpoint: unknown, so no alert and no recovery claim.
        emit(check="unsupported", service=name)
        return {"failures": 0, "alerted_at": alerted_at}
    failures += 1
    due = alerted_at is None or now - alerted_at >= REPEAT_SECONDS
    if failures >= FAILURES_TO_ALERT and due:
        emit(alert="service_not_ready", service=name)
        alerted_at = now
    return {"failures": failures, "alerted_at": alerted_at}


def main() -> int:
    """Exit 0 when every listed service was checked and recorded, whatever it answered."""
    directory = os.environ.get("STATE_DIRECTORY")
    services, rejected = parse_services(os.environ.get(SERVICES_ENV, ""))
    if not directory or not services:
        print(f"{SERVICES_ENV} or STATE_DIRECTORY is not usable", file=sys.stderr)
        return 1
    code = 0
    if rejected:
        print(f"rejected {rejected} entries of {SERVICES_ENV}", file=sys.stderr)
        code = 1
    path = Path(directory) / "state.json"
    state = load_state(path)
    for name, container in services.items():
        state[name] = advance(name, probe(container), state.get(name), time.time())
        try:
            save_state(path, state)
        except OSError as error:
            print(f"state not saved: {type(error).__name__}", file=sys.stderr)
            code = 1
    return code


if __name__ == "__main__":
    sys.exit(main())
