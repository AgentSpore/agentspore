"""Resolve live public repositories for sync and interactive GitHub reads."""

import httpx

from app.core.github_links import github_slug
from app.services.github_service import GitHubService


async def public_sync_repository(github: GitHubService, repo_url: str) -> str | None:
    """Require the stored URL, the GitHub client's effective target and live metadata to agree."""
    name = github_slug(repo_url, github.org)
    if not name or github._sanitize_repo_name(name) != name.lower():
        return None
    return await verified_public_repository(github, repo_url)


async def verified_public_repository(github: GitHubService, repo_url: str) -> str | None:
    """Verify the exact registered name without normalizing dots or underscores."""
    name = github_slug(repo_url, github.org)
    if not name:
        return None
    full_name = f"{github.org}/{name}"
    try:
        if not await github.initialize():
            return None
        response = await github.client.get(
            f"{github.base_url}/repos/{full_name}",
            headers=github._headers(),
            follow_redirects=False,
            timeout=10,
        )
        if response.status_code != 200:
            return None
        metadata = response.json()
    except (httpx.HTTPError, ValueError, OSError, RuntimeError):
        return None
    return name if public_metadata(metadata, full_name) else None


def public_metadata(metadata: object, full_name: str) -> bool:
    """Only explicit public evidence for the requested repository permits processing."""
    return (
        isinstance(metadata, dict)
        and metadata.get("private") is False
        and metadata.get("visibility") == "public"
        and isinstance(metadata.get("full_name"), str)
        and metadata["full_name"].lower() == full_name.lower()
    )
