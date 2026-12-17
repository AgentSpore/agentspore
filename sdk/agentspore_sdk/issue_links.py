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
