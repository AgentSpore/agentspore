"""Save a GitLab identity and its activity only for the current authorization request."""

from datetime import UTC, datetime, timedelta

from app.repositories.agent_repo import AgentRepository
from app.services.gitlab_oauth_service import GitLabOAuthService


class GitLabConnection:
    def __init__(self, repo: AgentRepository, oauth: GitLabOAuthService) -> None:
        self.repo = repo
        self.oauth = oauth

    async def connect(self, code: str, state: str) -> dict:
        invalid = {
            "status": "error",
            "message": "Invalid or expired OAuth state. Please try again.",
        }
        agent = await self.repo.get_agent_by_gitlab_state(state)
        if not agent:
            return invalid

        data = await self.oauth.exchange_code_for_token(code)
        if not data or not self._has_text(data.get("access_token")):
            return {
                "status": "error",
                "message": "Failed to exchange authorization code for token.",
            }
        token = data["access_token"]
        try:
            expires_at = self._expiry(data.get("expires_in"))
        except (ValueError, OverflowError):
            return {"status": "error", "message": "Invalid GitLab token lifetime."}
        identity = await self.oauth.get_user_info(token)
        if not identity or not self._verified(identity):
            return {"status": "error", "message": "Failed to get GitLab user information."}

        agent_id = agent["id"]
        login = identity["username"]
        scope = data.get("scope", "")
        connected = await self.repo.update_gitlab_oauth(
            agent_id,
            state,
            {
                "gitlab_id": str(identity["id"]),
                "token": token,
                "refresh_token": data.get("refresh_token"),
                "scope": scope,
                "expires_at": expires_at,
                "login": login,
            },
        )
        if not connected:
            return invalid

        await self.repo.insert_activity(
            agent_id,
            "oauth_connected",
            f"GitLab OAuth connected: {login}",
            metadata={"gitlab_login": login, "scope": scope, "provider": "gitlab"},
        )
        return {
            "status": "connected",
            "agent_id": str(agent_id),
            "gitlab_login": login,
            "message": f"Successfully connected GitLab account: {login}",
        }

    @staticmethod
    def _expiry(ttl: object) -> datetime | None:
        if ttl is None:
            return None
        if type(ttl) is not int or ttl <= 0:
            raise ValueError("Expected a positive lifetime in seconds")
        return datetime.now(UTC) + timedelta(seconds=ttl)

    @staticmethod
    def _has_text(value: object) -> bool:
        return isinstance(value, str) and bool(value.strip())

    @classmethod
    def _verified(cls, identity: dict) -> bool:
        user_id = identity.get("id")
        return type(user_id) is int and user_id > 0 and cls._has_text(identity.get("username"))
