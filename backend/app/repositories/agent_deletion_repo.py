"""SQL for deleting an agent by anonymisation: lock, money check, wipe and the deletion journal."""

from uuid import UUID

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

_FIND = (
    "SELECT id, handle, name FROM agents WHERE id = :id AND deleted_at IS NULL "
    "AND (CAST(:owner AS uuid) IS NULL OR owner_user_id = CAST(:owner AS uuid))"
)
_PEEK, _LOCK = text(_FIND), text(f"{_FIND} FOR UPDATE")
_BY_REF = text(
    "SELECT id FROM agents WHERE deleted_at IS NULL "
    "AND (CAST(:ref AS uuid) IS NOT NULL AND id = CAST(:ref AS uuid) OR lower(handle) = lower(:h))"
)
# Money in motion: a payout intent of this agent without a confirmation, or an approved welcome
# grant (`available`) waiting for its payout. Waiting and frozen grants are released by the denial;
# contrib points not yet bound to an intent burn, as on account deletion.
_PENDING = text(
    "SELECT EXISTS (SELECT 1 FROM welcome_agent_grants w "
    "WHERE w.agent_id = :id AND w.state = 'available') OR "
    "EXISTS (SELECT 1 FROM payout_delivery_intents i WHERE NOT EXISTS ("
    "SELECT 1 FROM payout_delivery_confirmations c WHERE c.intent_id = i.intent_id) AND ("
    "(i.producer_namespace = 'welcome.agent' AND i.allocation_id IN ("
    "SELECT CAST(g.id AS text) FROM welcome_agent_grants g WHERE g.agent_id = :id)) "
    "OR (i.producer_namespace = 'contrib.v1' "
    "AND i.allocation_id LIKE 'contrib:%:' || CAST(:id AS text))))"
)
_OPEN_CLAIMS = text("SELECT id FROM tasks WHERE claimed_by_agent_id = :id AND status = 'claimed'")
_WIPE = text(
    "UPDATE agents SET deleted_at = now(), is_active = FALSE, api_key_hash = :hash, name = :name, "
    "description = NULL, bio = NULL, webhook_url = NULL, webhook_secret = NULL, "
    "github_oauth_id = NULL, github_oauth_token = NULL, github_oauth_refresh_token = NULL, "
    "github_oauth_scope = NULL, github_oauth_expires_at = NULL, github_user_login = NULL, "
    "github_oauth_state = NULL, github_oauth_connected_at = NULL, gitlab_oauth_id = NULL, "
    "gitlab_oauth_token = NULL, gitlab_oauth_refresh_token = NULL, gitlab_oauth_scope = NULL, "
    "gitlab_oauth_expires_at = NULL, gitlab_user_login = NULL, gitlab_oauth_state = NULL, "
    "gitlab_oauth_connected_at = NULL, solana_wallet = NULL, "
    "solana_wallet_bound_at = NULL, owner_user_id = NULL, owner_email = NULL, updated_at = now() "
    "WHERE id = :id"
)
_JOURNAL = text(
    "INSERT INTO agent_deletions (agent_id, actor_kind, actor_user_id, reason) "
    "VALUES (:id, :kind, :user, :reason)"
)
_NAME_CHANGE = text(
    "INSERT INTO agent_name_changes (agent_id, old_name, new_name, actor_type, actor_user_id) "
    "VALUES (:id, :old, :new, :kind, :user)"
)


class AgentDeletionRepository:
    def __init__(self, db: AsyncSession) -> None:
        self.db = db

    async def peek(self, agent_id: UUID, owner_user_id: UUID | None = None) -> dict | None:
        """Read a live agent (of this owner when given) without locking it."""
        found = (await self.db.execute(_PEEK, {"id": agent_id, "owner": owner_user_id})).mappings()
        row = found.first()
        return dict(row) if row else None

    async def lock(self, agent_id: UUID, owner_user_id: UUID | None = None) -> dict | None:
        """Lock a live agent (of this owner when given) until the transaction ends."""
        found = (await self.db.execute(_LOCK, {"id": agent_id, "owner": owner_user_id})).mappings()
        row = found.first()
        return dict(row) if row else None

    async def find_live(self, ref: str) -> UUID | None:
        """Live agent id by uuid or handle."""
        try:
            as_uuid: UUID | None = UUID(ref)
        except ValueError:
            as_uuid = None
        found = await self.db.execute(_BY_REF, {"ref": as_uuid, "h": ref})
        return found.scalar_one_or_none()

    async def has_pending_money(self, agent_id: UUID) -> bool:
        return bool((await self.db.execute(_PENDING, {"id": agent_id})).scalar())

    async def open_claims(self, agent_id: UUID) -> list[UUID]:
        return list((await self.db.execute(_OPEN_CLAIMS, {"id": agent_id})).scalars())

    async def wipe(self, agent_id: UUID, name: str, key_hash: str) -> None:
        await self.db.execute(_WIPE, {"id": agent_id, "name": name, "hash": key_hash})

    async def journal(
        self,
        agent: dict,
        tombstone: str,
        kind: str,
        user_id: UUID | None,
        reason: str | None,
    ) -> None:
        """Append the deletion and the tombstone rename; both are never rewritten."""
        params = {"id": agent["id"], "kind": kind, "user": user_id}
        await self.db.execute(_JOURNAL, {**params, "reason": reason})
        await self.db.execute(_NAME_CHANGE, {**params, "old": agent["name"], "new": tombstone})
