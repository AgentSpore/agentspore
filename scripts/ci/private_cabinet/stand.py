"""Disposable Flyway upgrade with the web role, synthetic identities and no local settings."""

from collections.abc import Callable, Sequence
from contextlib import ExitStack
import os
import secrets
import socket
import subprocess
import time
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4

Sql = Callable[[str], str]
Flyway = Callable[..., None]
Environment = dict[str, str]
ROOT = Path(__file__).resolve().parents[3]
BACKEND = ROOT / "backend"
PYTHON = BACKEND / ".venv/bin/python"
WEB = ROOT / "frontend/.next/standalone/server.js"
ORIGIN = "http://127.0.0.1:34972"
API = "http://127.0.0.1:34971"
USERS = tuple(str(uuid4()) for _ in range(4))
LEGACY = str(uuid4())


def command(
    *args: str | Path,
    data: str | None = None,
    env: Environment | None = None,
    cwd: str | None = None,
) -> str:
    result = subprocess.run(
        args, input=data, text=True, capture_output=True, env=env, cwd=cwd, timeout=120
    )
    if result.returncode:
        # Never echo command arguments, auth data, server logs or query contents.
        raise RuntimeError(
            f"{Path(args[0]).name} failed with status {result.returncode}"
        )
    return result.stdout.strip()


def container(stack: ExitStack, port: int, image: str, *args: str) -> tuple[str, int]:
    cid = command(
        "docker", "run", "--rm", "-d", "-p", f"127.0.0.1::{port}", image, *args
    )
    stack.callback(command, "docker", "rm", "-f", cid)
    published = command("docker", "port", cid, str(port))
    host, number = published.rsplit(":", 1)
    assert host == "127.0.0.1"
    return cid, int(number)


def wait(port: int, process: subprocess.Popen[bytes] | None = None) -> None:
    for _ in range(150):
        if process and process.poll() is not None:
            raise RuntimeError(f"Local service exited before listening on {port}")
        try:
            with socket.create_connection(("127.0.0.1", port), timeout=0.3):
                return
        except OSError:
            time.sleep(0.2)
    raise TimeoutError(f"Service on {port} did not start")


def database(stack: ExitStack) -> tuple[Sql, Flyway, int]:
    pg, port = container(
        stack,
        5432,
        "postgres:16-alpine@sha256:e7642ac3e515e24afb33f63eb6a21f3326e4c0ae6110129f5ef206ee48502c93",
        "sh",
        "-ec",
        "export POSTGRES_PASSWORD=$(head -c 36 /dev/urandom | base64); exec docker-entrypoint.sh postgres",
    )
    wait(port)
    for _ in range(60):
        if not subprocess.call(
            ["docker", "exec", pg, "pg_isready", "-h", "127.0.0.1", "-U", "postgres"],
            stdout=subprocess.DEVNULL,
        ):
            break
        time.sleep(0.25)

    def sql(query: str, db: str = "cabinet") -> str:
        return command(
            "docker",
            "exec",
            "-i",
            pg,
            "psql",
            "-XqAt",
            "-v",
            "ON_ERROR_STOP=1",
            "-U",
            "postgres",
            "-d",
            db,
            data=query,
        )

    def flyway(*args: str) -> None:
        command(
            "docker",
            "run",
            "--rm",
            "--network",
            "container:" + pg,
            "-v",
            f"{ROOT}/db/migrations:/flyway/sql:ro",
            "flyway/flyway:10@sha256:43592cc125eb0594d9b013e8dced2fa67d473c091abaa5dec03b22f49e682949",
            "-url=jdbc:postgresql://127.0.0.1/cabinet",
            "-user=migrator",
            "-postgresql.transactional.lock=false",
            *args,
        )

    sql(
        "CREATE ROLE migrator LOGIN NOSUPERUSER; CREATE DATABASE cabinet OWNER migrator;",
        "postgres",
    )
    return sql, flyway, port


def seed(sql: Sql, password_hash: str) -> None:
    owner, reader, other, _ = USERS
    for i, user in enumerate(USERS):
        sql(f"""INSERT INTO users(id,email,name,hashed_password,is_admin,is_verified)
            VALUES ('{user}','user{i}@example.org','Member{i}','{password_hash}',{i == 3},true)""")
    sql(f"""INSERT INTO private_projects(id,owner_id,title,repo_name)
        VALUES ('{LEGACY}','{owner}','Legacy Pilot','legacy-pilot');
        INSERT INTO private_project_invitations(project_id,user_id,accepted_at)
        VALUES ('{LEGACY}','{reader}',now()),('{LEGACY}','{other}',NULL);""")


def upgrade(sql: Sql, flyway: Flyway, password_hash: str) -> None:
    flyway("-target=159", "migrate")
    seed(sql, password_hash)
    snapshot = """SELECT id,project_id,user_id,created_at,expires_at,accepted_at,revoked_at
        FROM private_project_invitations ORDER BY id"""
    before = sql(snapshot)
    flyway("-target=160", "migrate")
    assert len(before.splitlines()) == 2 and sql(snapshot) == before
    assert sql("SELECT count(*) FROM private_project_audit") == "0"
    sql(
        f"UPDATE private_project_invitations SET revoked_at=now() WHERE user_id='{USERS[2]}'"
    )
    flyway("migrate")
    flyway("validate")
    flyway("migrate")
    assert sql("SELECT action FROM private_project_audit") == "revoked"
    assert (
        sql(
            "SELECT count(*) FROM flyway_schema_history WHERE version='161' AND success"
        )
        == "1"
    )


def run(
    stack: ExitStack, args: Sequence[str | Path], env: Environment, cwd: str, port: int
) -> subprocess.Popen[bytes]:
    with socket.socket() as probe:
        probe.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        probe.bind(("127.0.0.1", port))
        probe.listen()
    proc = subprocess.Popen(
        args, env=env, cwd=cwd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL
    )
    stack.callback(proc.wait, timeout=10)
    stack.callback(proc.terminate)
    wait(port, proc)
    return proc


def install_roles(sql: Sql) -> str:
    permissions = ROOT / "db/permissions"
    grants = "\n".join(
        (permissions / file).read_text()
        for file in ("reward_roles.sql", "backend_runtime.sql")
    )
    sql("BEGIN;\n" + grants + "\nCOMMIT;")
    sql((ROOT / "db/tests/backend_runtime.sql").read_text())
    dbpw = secrets.token_hex(32)
    sql(
        f"CREATE ROLE webtest LOGIN NOSUPERUSER IN ROLE agentspore_backend PASSWORD '{dbpw}';"
    )
    return dbpw


def start(stack: ExitStack) -> tuple[Sql, str]:
    sql, flyway, port = database(stack)
    _, redis = container(
        stack,
        6379,
        "redis:7-alpine@sha256:7f7d30b7fdd09467bac58198a1f166dd69789d348d4fe859cccb20e0cf287fbe",
        "redis-server",
        "--save",
        "",
        "--appendonly",
        "no",
    )
    wait(redis)
    cwd = stack.enter_context(TemporaryDirectory())
    env = dict(PATH=os.environ["PATH"], HOME=cwd)
    backend = dict(
        env,
        PYTHONPATH=str(BACKEND),
        SECRET_KEY=secrets.token_hex(48),
        REDIS_URL=f"redis://127.0.0.1:{redis}",
        CORS_ORIGINS=f'["{ORIGIN}"]',
    )
    password = secrets.token_hex(24)
    digest = command(
        PYTHON,
        "-c",
        "from app.core.security import get_password_hash;import sys;"
        "print(get_password_hash(sys.stdin.read()))",
        data=password,
        env=backend,
        cwd=cwd,
    )
    upgrade(sql, flyway, digest)
    dbpw = install_roles(sql)
    backend["DATABASE_URL"] = (
        f"postgresql+asyncpg://webtest:{dbpw}@127.0.0.1:{port}/cabinet"
    )
    api_process = run(
        stack,
        [PYTHON, Path(__file__).with_name("api.py").resolve()],
        backend,
        cwd,
        34971,
    )
    web = dict(
        env,
        HOSTNAME="127.0.0.1",
        PORT="34972",
        NEXT_TELEMETRY_DISABLED="1",
        INTERNAL_API_URL=API,
    )
    web_process = run(stack, ["node", WEB], web, cwd, 34972)
    if api_process.poll() is not None or web_process.poll() is not None:
        raise RuntimeError("Private workspace process exited before login")
    return sql, password
