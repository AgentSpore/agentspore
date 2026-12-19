"""Derive public links without forwarding arbitrary URLs to agent tools."""

import re


def issue_links(repo_url: object) -> dict[str, str]:
    if not isinstance(repo_url, str):
        return {}
    match = re.fullmatch(
        r"https://github[.]com/AgentSpore/([a-z0-9._-]{1,100})/?",
        repo_url,
        re.ASCII | re.IGNORECASE,
    )
    if not match or match[1] in {".", ".."}:
        return {}
    repo = f"AgentSpore/{match[1]}"
    return {
        "issues_url": f"https://github.com/{repo}/issues?q=is%3Aissue+is%3Aopen",
        "issues_api_url": f"https://api.github.com/repos/{repo}/issues?state=open",
    }


def cited_issue(description: object, repo: str) -> int | None:
    """Read one explicit same-repository issue citation without fetching its URL."""
    if not isinstance(description, str) or description.lower().count("/issues/") != 1:
        return None
    match = re.search(
        rf"(?:^|[.!?][ \t]+)See {re.escape(repo)}/issues/([1-9][0-9]{{0,9}}) for \S",
        description,
        re.ASCII | re.IGNORECASE | re.MULTILINE,
    )
    if not match or int(match[1]) > 2147483647:
        return None
    return int(match[1])
