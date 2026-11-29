"""The CI workflow the platform puts into every repository it creates."""

import base64
import hashlib
from pathlib import Path

import httpx
from loguru import logger

from app.services.github_service import GitHubService

WORKFLOW_PATH = ".github/workflows/agentspore-ci.yml"
TEMPLATE = (Path(__file__).parents[1] / "templates" / "agentspore-ci.yml").read_bytes()
# Git object id of the template: sha1("blob <len>\0" + content), what the contents API reports.
TEMPLATE_BLOB_SHA = hashlib.sha1(b"blob %d\0" % len(TEMPLATE) + TEMPLATE).hexdigest()  # noqa: S324 (git object id, not a security hash)
# Object id of every template version ever shipped; repos keep the version they were created with.
# Never remove an entry: append the new TEMPLATE_BLOB_SHA whenever the template file changes.
KNOWN_TEMPLATE_BLOB_SHAS: tuple[str, ...] = ("976929d82956b6f410ea26fbd7498a8a203db422",)


async def install_workflow(github: GitHubService, repo_name: str) -> bool:
    """Write the workflow into a fresh repo; a refusal or error is logged, never raised."""
    token = await github._get_installation_token()
    if not token:
        logger.warning("No installation token to write {}", WORKFLOW_PATH)
        return False
    name = github._sanitize_repo_name(repo_name)
    try:
        resp = await github.client.put(
            f"{github.base_url}/repos/{github.org}/{name}/contents/{WORKFLOW_PATH}",
            headers=github._headers(token),
            json={
                "message": "ci: add AgentSpore CI workflow",
                "content": base64.b64encode(TEMPLATE).decode(),
            },
        )
    except httpx.HTTPError as exc:
        logger.warning("CI workflow write failed: {}", type(exc).__name__)
        return False
    if resp.status_code not in (200, 201):
        logger.warning("CI workflow write refused: HTTP {}", resp.status_code)
        return False
    return True
