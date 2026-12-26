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
# A full pass must fit TimeoutStartSec of the unit: 12 * EXEC_SECONDS = 240 s under 5 min.
MAX_SERVICES = 12


def probe_source(port: int = 8000) -> str:
    """Program run inside the service container: prints the HTTP status of /ready.

    http.client takes no proxy from the environment and follows no redirect.
    """
    return f"""
import http.client
connection = http.client.HTTPConnection("127.0.0.1", {port}, timeout={PROBE_SECONDS})
connection.request("GET", "/ready")
print(connection.getresponse().status)
"""


def emit(**fields: str) -> None:
    print(json.dumps(fields), flush=True)


def parse_services(value: str) -> tuple[dict[str, str], int]:
    """Safe `name=container` pairs and the number of rejected entries."""
    services, rejected = {}, 0
    for entry in value.split():
        name, _, container = entry.partition("=")
        safe = NAME.fullmatch(name) and CONTAINER.fullmatch(container)
        if safe and name not in services and len(services) < MAX_SERVICES:
            services[name] = container
        else:
            rejected += 1
    return services, rejected


def probe(container: str) -> str:
    """HTTP status of /ready as text, or an empty string when the container gave none."""
    argv = ["docker", "exec", container, "python", "-c", probe_source()]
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
    failures = failures if type(failures) is int and failures >= 0 else 0
    alerted_at = alerted_at if type(alerted_at) in (int, float) else None
    if status == "200":
        if alerted_at is not None:
            emit(alert="service_ready_again", service=name)
        return {"failures": 0, "alerted_at": None}
    failures += 1
    # Comparisons only: a damaged time (NaN, future, huge) is due and cannot overflow.
    due = alerted_at is None or not now - REPEAT_SECONDS < alerted_at <= now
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
    # A service that left the list starts from zero when it is listed again.
    state = {name: old for name, old in load_state(path).items() if name in services}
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
