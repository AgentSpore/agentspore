"""Send real requests through the production API rate limits in the pinned Caddy build."""

import http.client
import os
import uuid
from pathlib import Path

import pytest
from test_service_access_logs import DEPLOY, IMAGE, docker, wait_ready

CHANGES = ["PUT", "PATCH", "DELETE"]


def api_limits() -> str:
    """The general limits exactly as deployed, without the auth ones before them."""
    source = (DEPLOY / "Caddyfile").read_text()
    return source[source.index("\t# General API:") : source.index("\t# /metrics")]


@pytest.fixture
def edge(tmp_path: Path):
    """Own one bounded Caddy process that answers 200 to everything within the limits."""
    config = "{\n admin off\n auto_https off\n}\n"
    config += f"http://:8080 {{\n{api_limits()}\n respond 200\n}}\n"
    (tmp_path / "Caddyfile").write_text(config)
    name = "api-limit-test-" + uuid.uuid4().hex
    limits = ["--cpus", ".5", "--memory", "128m", "--pids-limit", "64"]
    user = ["--user", f"{os.getuid()}:{os.getgid()}"]
    files = ["-p", "127.0.0.1::8080", "-v", f"{tmp_path}:/fixture:ro"]
    command = ["caddy", "run", "--config", "/fixture/Caddyfile"]
    docker("run", "-d", "--name", name, *user, *limits, *files, IMAGE, *command)
    try:
        port = int(docker("port", name, "8080/tcp").strip().rsplit(":", 1)[1])
        wait_ready(port)
        yield port
    finally:
        docker("rm", "-f", name)


def status(port: int, method: str, path: str = "/api/v1/anything") -> int:
    connection = http.client.HTTPConnection("127.0.0.1", port, timeout=3)
    try:
        connection.request(method, path)
        return connection.getresponse().status
    finally:
        connection.close()


def test_changes_share_one_limit_apart_from_posts(edge) -> None:
    allowed = [status(edge, CHANGES[i % 3]) for i in range(60)]
    assert allowed == [200] * 60
    assert [status(edge, method) for method in CHANGES] == [429] * 3
    # Neither reading nor posting is used up by changes, and pages have no limit here.
    assert status(edge, "GET") == status(edge, "POST") == 200
    assert status(edge, "DELETE", "/page") == 200


def test_posts_keep_their_limit(edge) -> None:
    assert [status(edge, "POST") for _ in range(60)] == [200] * 60
    assert status(edge, "POST") == 429
    assert status(edge, "DELETE") == 200
