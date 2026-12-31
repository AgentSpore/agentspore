"""Static check: the edge must not overwrite the sandbox headers the backend sets on blog images."""

import re
from pathlib import Path

import pytest

CADDYFILE = Path(__file__).resolve().parents[2] / "deploy" / "Caddyfile"
MEDIA = "/api/v1/blog/media/*"


@pytest.fixture(scope="module")
def site_block() -> str:
    match = re.search(r"(?ms)^\(agentspore_site\) \{\n(.*?)^\}\n", CADDYFILE.read_text())
    assert match, "no (agentspore_site) snippet"
    return match.group(1)


def header_blocks(site_block: str) -> list[tuple[str, str]]:
    """(matcher, body) of every multi-line `header` directive of the site snippet."""
    return re.findall(r"(?ms)^\theader(?: (\S+))? \{\n(.*?)^\t\}", site_block)


def test_site_security_headers_skip_the_media_path(site_block):
    private = "/profile/private /profile/private/*"
    assert f"\t@not_blog_media not path {MEDIA} {private}" in site_block.splitlines()
    assert f"\t@private_workspace path {private}" in site_block.splitlines()
    carrying_csp = [m for m, body in header_blocks(site_block) if "Content-Security-Policy" in body]
    assert sorted(carrying_csp) == ["@not_blog_media", "@private_workspace"]


def test_no_unmatched_header_block_can_overwrite_media_headers(site_block):
    unmatched = [body for m, body in header_blocks(site_block) if not m]
    assert unmatched == []


def test_media_path_only_loses_the_server_field(site_block):
    assert re.search(rf"(?m)^\theader {re.escape(MEDIA)} -Server$", site_block)
    assert f"header {MEDIA} Content-Security-Policy" not in site_block
