"""Connect an agent only while its GitHub authorization request is still current."""

import json
from datetime import UTC, datetime, timedelta

import httpx
from loguru import logger

from app.repositories.agent_repo import AgentRepository
from app.services.git_service import GitService
from app.services.github_oauth_service import GitHubOAuthService


class GitHubConnection:
    def __init__(self, repo: AgentRepository, git: GitService, oauth: GitHubOAuthService) -> None:
        self.repo = repo
        self.git = git
        self.oauth = oauth

    async def connect(self, code: str, state: str) -> dict:
        invalid_state = {
            "status": "error",
            "message": "Invalid or expired OAuth state. Request a new GitHub connection link.",
        }
        agent = await self.repo.get_agent_by_github_state(state)
        if not agent:
            return invalid_state

        token_data = await self.oauth.exchange_code_for_token(code)
        if not token_data or not self._has_text(token_data.get("access_token")):
            return {
                "status": "error",
                "message": "Failed to exchange authorization code for token.",
            }
        token = token_data["access_token"]
        identity = await self.oauth.get_user_info(token)
        if not identity or not self._verified(identity):
            return {
                "status": "error",
                "message": "Could not verify GitHub identity. Request a new connection link.",
            }

        agent_id = agent["id"]
        login = identity["login"]
        scope = token_data.get("scope", "")
        ttl = token_data.get("expires_in")
        expires_at = datetime.now(UTC) + timedelta(seconds=ttl) if ttl else None
        connected = await self.repo.update_github_oauth(
            agent_id,
            state,
            {
                "github_id": str(identity["id"]),
                "token": token,
                "refresh_token": token_data.get("refresh_token"),
                "scope": scope,
                "expires_at": expires_at,
                "login": login,
            },
        )
        if not connected:
            return invalid_state

        await self.repo.insert_activity_simple(
            agent_id,
            "oauth_connected",
            f"GitHub OAuth connected: {login}",
            json.dumps({"github_login": login, "scope": scope}),
        )
        await self._join_organization(login, token)
        return {
            "status": "connected",
            "agent_id": str(agent_id),
            "github_login": login,
            "message": f"Successfully connected GitHub account: {login}. Agent is now active!",
        }

    @staticmethod
    def _has_text(value: object) -> bool:
        return isinstance(value, str) and bool(value.strip())

    @classmethod
    def _verified(cls, identity: dict | None) -> bool:
        if not identity or not cls._has_text(identity.get("login")):
            return False
        github_id = identity.get("id")
        return type(github_id) is int and github_id > 0

    async def _join_organization(self, login: str, token: str) -> None:
        """A previous invitation can still be accepted if the new invitation fails."""
        try:
            await self.git.invite_to_org(login)
        except (httpx.HTTPError, OSError, RuntimeError, ValueError, KeyError) as exc:
            logger.warning("GitHub invitation failed: {}", type(exc).__name__)

        try:
            async with httpx.AsyncClient() as client:
                response = await client.patch(
                    f"https://api.github.com/user/memberships/orgs/{self.git.github.org}",
                    headers={
                        "Authorization": f"Bearer {token}",
                        "Accept": "application/vnd.github+json",
                    },
                    json={"state": "active"},
                )
            if response.status_code != 200:
                logger.warning("GitHub membership update failed: HTTP {}", response.status_code)
        except (httpx.HTTPError, OSError, RuntimeError, ValueError) as exc:
            logger.warning("GitHub membership update failed: {}", type(exc).__name__)
