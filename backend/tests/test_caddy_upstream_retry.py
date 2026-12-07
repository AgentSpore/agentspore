"""Static check: the edge retries upstream dial errors while a container restarts."""

import re
from pathlib import Path

import pytest

CADDYFILE = Path(__file__).resolve().parents[2] / "deploy" / "Caddyfile"
PROXY = re.compile(
    r"^([ \t]*)reverse_proxy\s+(?:@\S+\s+|/\S*\s+)?(?:https?://)?"
    r"(?:backend:8000|frontend:3000)(.*)$",
    re.M,
)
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


def directive_seconds(snippet: str, directive: str) -> float:
    match = re.search(rf"^\s*{directive} (\S+)$", snippet, re.M)
    assert match, f"{directive} missing"
    return seconds(match.group(1))


def proxy_blocks(text: str) -> list[tuple[str, str]]:
    """Per backend/frontend proxy: its line and its block body (empty for a one-line proxy)."""
    blocks = []
    for m in PROXY.finditer(text):
        body = ""
        if m.group(2).strip() == "{":
            end = re.search(rf"^{m.group(1)}\}}$", text[m.end() :], re.M)
            assert end, f"unclosed block: {m.group(0).strip()}"
            body = text[m.end() : m.end() + end.start()]
        blocks.append((m.group(0).strip(), body))
    return blocks


def test_snippet_retries_for_a_bounded_time(snippet):
    assert 0 < directive_seconds(snippet, "lb_try_duration") <= 60


def test_snippet_polls_at_a_sane_interval(snippet):
    assert 0.1 <= directive_seconds(snippet, "lb_try_interval") <= 1


def test_every_backend_and_frontend_proxy_imports_the_snippet(text):
    bare = [line for line, body in proxy_blocks(text) if "import upstream_retry" not in body]
    assert not bare, f"proxies without upstream_retry: {bare}"


def test_no_proxy_overrides_the_snippet(text):
    overriding = [
        line
        for line, body in proxy_blocks(text)
        if re.search(r"\blb_try_(duration|interval)\b", body)
    ]
    assert not overriding, f"proxies overriding the retry window: {overriding}"


def test_proxies_exist(text):
    assert len(proxy_blocks(text)) == 14
