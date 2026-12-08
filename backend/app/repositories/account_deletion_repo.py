"""SQL for anonymising a user account."""

from uuid import UUID

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

_LOCK_USER = text("SELECT email FROM users WHERE id = :id FOR UPDATE")
# Non-final money states: a welcome grant not yet denied, a payout not yet confirmed or failed.
_PENDING = text(
    "SELECT EXISTS (SELECT 1 FROM welcome_reward_grants WHERE owner_user_id = :id "
    "AND state IN ('application', 'frozen', 'available')) "
    "OR EXISTS (SELECT 1 FROM token_payouts WHERE user_id = :id "
    "AND status IN ('pending', 'sent'))"
)
_ANONYMISE = text(
    "UPDATE users SET email = :email, name = 'Deleted user', hashed_password = NULL, "
    "avatar_url = NULL, oauth_provider = NULL, oauth_id = NULL, oauth_account_created_at = NULL, "
    "wallet_address = NULL, wallet_connected_at = NULL, solana_wallet = NULL, "
    "verification_token = NULL, verification_expires_at = NULL, verification_email = NULL, "
    "verification_purpose = NULL, email_proof_email = NULL, email_proof_at = NULL, "
    "email_proof_source = NULL, updated_at = NOW() WHERE id = :id"
)
_ORPHAN_AGENTS = text(
    "UPDATE agents SET owner_user_id = NULL, owner_email = NULL WHERE owner_user_id = :id"
)


class AccountDeletionRepository:
    def __init__(self, db: AsyncSession) -> None:
        self.db = db

    async def lock_email(self, user_id: UUID) -> str | None:
        """Lock the user row until the transaction ends; its email, or None when absent."""
        return (await self.db.execute(_LOCK_USER, {"id": user_id})).scalar_one_or_none()

    async def has_pending_money(self, user_id: UUID) -> bool:
        return bool((await self.db.execute(_PENDING, {"id": user_id})).scalar())

    async def anonymise(self, user_id: UUID, email: str) -> None:
        await self.db.execute(_ANONYMISE, {"id": user_id, "email": email})
        await self.db.execute(_ORPHAN_AGENTS, {"id": user_id})
