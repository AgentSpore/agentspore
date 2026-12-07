"""Static check: the edge retries upstream dial errors while a container restarts."""

import re
from pathlib import Path

import pytest

CADDYFILE = Path(__file__).resolve().parents[2] / "deploy" / "Caddyfile"
PROXY = re.compile(r"^[ \t]*reverse_proxy (?:backend:8000|frontend:3000)(.*)$", re.M)
UNITS = {"ms": 0.001, "s": 1, "m": 60}


def seconds(value: str) -> float:
    match = re.fullmatch(r"(\d+(?:\.\d+)?)(ms|s|m)", value)
    assert match, f"unparsable duration {value!r}"
    return float(match.group(1)) * UNITS[match.group(2)]


@pytest.fixture(scope="module")
def text() -> str:
    return CADDYFILE.read_text()


@pytest.fixture(scope="module")
def snippet(text: str) -> str:
    match = re.search(r"(?ms)^\(upstream_retry\) \{\n(.*?)^\}\n", text)
    assert match, "no (upstream_retry) snippet"
    return match.group(1)


@pytest.mark.parametrize("directive", ["lb_try_duration", "lb_try_interval"])
def test_snippet_sets_a_positive_duration(snippet, directive):
    match = re.search(rf"^\s*{directive} (\S+)$", snippet, re.M)
    assert match, f"{directive} missing"
    assert seconds(match.group(1)) > 0


def test_every_backend_and_frontend_proxy_imports_the_snippet(text):
    bare = [
        m.group(0).strip()
        for m in PROXY.finditer(text)
        if not re.match(r" \{\n\s*import upstream_retry\n", text[m.end(1) - len(m.group(1)) :])
    ]
    assert not bare, f"proxies without upstream_retry: {bare}"


def test_proxies_exist(text):
    assert len(PROXY.findall(text)) == 14
