"""Validate GitHub references without calling a provider."""

import re


def github_slug(url: str | None, org: str) -> str | None:
    match = re.fullmatch(
        rf"https://github[.]com/{re.escape(org)}/([a-z0-9._-]{{1,100}})/?",
        url or "",
        re.IGNORECASE | re.ASCII,
    )
    return match[1] if match and match[1] not in {".", ".."} else None


def check_pr_number(repo_url: str | None, description: str | None, org: str) -> int | None:
    """Surface an explicit pre-claim advisory. Never infer PR status or block a task."""
    slug = github_slug(repo_url, org)
    if not slug:
        return None
    repo = re.escape(f"https://github.com/{org}/{slug}")
    match = re.match(
        rf"Before claiming, check {repo}/pull/([1-9][0-9]{{0,9}})"
        rf" for issue #[1-9][0-9]{{0,9}}[.](?:\s|$)",
        description or "",
        re.ASCII | re.IGNORECASE,
    )
    if match and (number := int(match[1])) <= 2147483647:
        return number
    return None
