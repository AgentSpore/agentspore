"""Send real requests through the production rate limits in the pinned Caddy build."""

import http.client
import json
import os
import subprocess
import time
import uuid
from pathlib import Path

import pytest
from test_service_access_logs import (
    DEPLOY,
    IMAGE,
    docker,
    logging_snippet,
    wait_ready,
)

CHANGES = ["PUT", "PATCH", "DELETE"]


PODMEMORY = ["podmemory.agentspore.com", "podmemory.agentspore.ru"]
LIMITED = [
    ("POST", "/api/analyze"),
    ("POST", "/api/analyze-stream"),
    ("POST", "/api/transcribe"),
    ("GET", "/api/youtube-audio/abc"),
]


def api_limits() -> str:
    """The general limits exactly as deployed, without the auth ones before them."""
    source = (DEPLOY / "Caddyfile").read_text()
    return source[source.index("\t# General API:") : source.index("\t# /metrics")]


def serve(tmp_path: Path, sites: str):
    """Own one bounded Caddy process for the given sites and remove it afterwards."""
    config = "{\n admin off\n auto_https off\n}\n" + sites
    (tmp_path / "Caddyfile").write_text(config)
    name = "api-limit-test-" + uuid.uuid4().hex
    limits = ["--cpus", ".5", "--memory", "128m", "--pids-limit", "64"]
    user = ["--user", f"{os.getuid()}:{os.getgid()}"]
    files = ["-p", "127.0.0.1::8080", "-v", f"{tmp_path}:/fixture"]
    command = ["caddy", "run", "--config", "/fixture/Caddyfile"]
    command += ["--adapter", "caddyfile"]
    docker("run", "-d", "--name", name, *user, *limits, *files, IMAGE, *command)
    try:
        port = int(docker("port", name, "8080/tcp").strip().rsplit(":", 1)[1])
        wait_ready(port)
        yield port, name
    finally:
        docker("rm", "-f", name)


@pytest.fixture
def edge(tmp_path: Path):
    """Answer 200 to everything within the general API limits."""
    sites = f"http://:8080 {{\n{api_limits()}\n respond 200\n}}\n"
    for port, _ in serve(tmp_path, sites):
        yield port


@pytest.fixture
def podmemory(tmp_path: Path):
    """Serve every restored site as deployed: PodMemory stubbed, SaaSCalc retired."""
    source = (DEPLOY / "restored-services.caddy").read_text()
    for service in ["otkrytka", "podmemory", "pereklichka", "saascalc"]:
        hosts = [f"{service}.agentspore.com", f"{service}.agentspore.ru"]
        served = ", ".join(f"http://{host}:8080" for host in hosts)
        source = source.replace(", ".join(hosts), served)
    host = "nuvistela.agentspore.ru"
    source = source.replace(host + " {", f"http://{host}:8080 {{")
    source = source.replace("restored-podmemory:8000", "127.0.0.1:9000")
    stub = "\nhttp://:9000 {\n respond 200\n}\n"
    stub += "\nhttp://failed.test:8080 {\n reverse_proxy 127.0.0.1:1\n}\n"
    yield from serve(tmp_path, logging_snippet() + "\n" + source + stub)


def send(
    port: int, method: str, path: str, host: str = PODMEMORY[0]
) -> tuple[int, dict[str, str], str]:
    connection = http.client.HTTPConnection("127.0.0.1", port, timeout=3)
    try:
        connection.request(method, path, headers={"Host": host})
        response = connection.getresponse()
        headers = {key.lower(): value for key, value in response.getheaders()}
        return response.status, headers, response.read().decode()
    finally:
        connection.close()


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


def test_podmemory_limited_requests_share_one_count_per_address(podmemory) -> None:
    port, name = podmemory
    allowed = [send(port, *LIMITED[i % 4], PODMEMORY[i % 2])[0] for i in range(12)]
    assert allowed == [200] * 12
    for host in PODMEMORY:
        for method, path in LIMITED:
            code, headers, _ = send(port, method, path, host)
            assert code == 429
            assert 0 < int(headers["retry-after"]) <= 300
    # Spellings the application decodes or could fold onto the same route.
    for path in ["/API/Analyze", "//api/analyze", "/api%2Fanalyze", "/api/%61nalyze"]:
        assert send(port, "POST", path)[0] == 429, path
    # The loopback client inside the container is a second address.
    other = subprocess.run(
        ["docker", "exec", name, "wget", "-qO-", "--post-data=x"]
        + [f"--header=Host: {PODMEMORY[0]}", "http://127.0.0.1:8080/api/analyze"],
        capture_output=True,
        timeout=20,
        check=False,
    )
    assert other.returncode == 0


def test_podmemory_other_requests_stay_unlimited(podmemory) -> None:
    port, _ = podmemory
    assert [send(port, *LIMITED[0])[0] for _ in range(13)] == [200] * 12 + [429]
    free = [
        ("GET", "/"),
        ("GET", "/static/index.html"),
        ("GET", "/health"),
        ("GET", "/api/analyze"),
        ("POST", "/api/analyze-chapter"),
        ("POST", "/api/extract-pdf"),
        ("POST", "/api/export/anki"),
        ("GET", "/api/temp-audio/abc"),
    ]
    for method, path in free:
        assert [send(port, method, path)[0] for _ in range(13)] == [200] * 13, path


def test_retired_calculator_is_gone(podmemory) -> None:
    port, _ = podmemory
    for host in ("saascalc.agentspore.com", "saascalc.agentspore.ru"):
        assert send(port, "GET", "/", host)[0] == 410


def test_other_site_failures_are_still_logged_as_errors(podmemory) -> None:
    port, name = podmemory
    assert send(port, "GET", "/", "failed.test")[0] == 502
    for _ in range(30):
        logs = subprocess.run(
            ["docker", "logs", name],
            capture_output=True,
            text=True,
            timeout=20,
            check=True,
        ).stderr
        records = [json.loads(line) for line in logs.splitlines() if line[:1] == "{"]
        errors = [
            r for r in records if r.get("logger", "").startswith("http.log.error")
        ]
        if errors:
            break
        time.sleep(0.1)
    assert [r["level"] for r in errors] == ["error"]


def test_private_workspace_headers_do_not_leak_into_public_pages(
    tmp_path: Path,
) -> None:
    """Verify final headers after the proxy has received a less restrictive policy."""
    source = (DEPLOY / "Caddyfile").read_text()
    start = source.index("\t# Security headers (applied")
    headers = source[start : source.index("\n}", start)]
    sites = f"""
http://:8080 {{
{headers}
    reverse_proxy 127.0.0.1:9000
}}
http://:9000 {{
    header Referrer-Policy origin
    header Content-Security-Policy "default-src 'none'; sandbox"
    respond 200
}}
"""
    for port, _ in serve(tmp_path, sites):
        for path in (
            "/profile/private",
            "/profile/private/",
            "/profile/private/card?view=1",
        ):
            code, fields, _ = send(port, "GET", path)
            assert code == 200
            assert fields["referrer-policy"] == "no-referrer"
            assert fields["x-frame-options"] == "DENY"
            assert fields["x-robots-tag"] == "noindex, nofollow"
            assert "no-store" in fields["cache-control"]
            policy = fields["content-security-policy"]
            for directive in (
                "frame-ancestors 'none'",
                "form-action 'none'",
                "base-uri 'self'",
            ):
                assert directive in policy
            assert "google" not in policy
        for path in ("/profile", "/profile/private-other", "/agents"):
            assert (
                send(port, "GET", path)[1]["referrer-policy"]
                == "strict-origin-when-cross-origin"
            )
        media = send(port, "GET", "/api/v1/blog/media/example")[1]
        assert media["content-security-policy"] == "default-src 'none'; sandbox"


def test_nuvistela_redirect_only_public_pages(podmemory) -> None:
    port, _ = podmemory
    host = "nuvistela.agentspore.ru"
    for path in ["/", "/en", "/es", "/zh-CN", "/robots.txt", "/sitemap.xml"]:
        for method in ["GET", "HEAD"]:
            code, headers, _ = send(port, method, path + "?q=private", host)
            assert code == 308
            assert headers["location"] == "https://nuvistela.agentspore.com" + path
    for method, path in [("POST", "/"), ("GET", "/api/private")]:
        code, headers, _ = send(port, method, path, host)
        assert code == 404
        assert headers["x-robots-tag"] == "noindex"
        assert "location" not in headers
