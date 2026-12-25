"""SQL for anonymising a user account."""

from uuid import UUID

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

_EMAIL = "SELECT email FROM users WHERE id = :id"
_PEEK_USER, _LOCK_USER = text(_EMAIL), text(f"{_EMAIL} FOR UPDATE")
# Money in motion only: a welcome payout intent without a confirmation, or a token payout not yet
# confirmed. Grants without an intent are forfeited: the wallet is cleared and the payout linker
# only picks grants whose user has a wallet.
_PENDING = text(
    "SELECT EXISTS (SELECT 1 FROM welcome_reward_grants g "
    "JOIN payout_delivery_intents i ON i.producer_namespace = 'welcome' "
    "AND i.allocation_id = CAST(g.id AS text) "
    "WHERE g.owner_user_id = :id AND NOT EXISTS ("
    "SELECT 1 FROM payout_delivery_confirmations c WHERE c.intent_id = i.intent_id)) "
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
# Sender names are copied into messages at send time; the user id column ties them back.
_SENDER_NAME_TABLES = ("agent_messages", "project_messages", "team_messages")
_ORPHAN_AGENTS = text(
    "UPDATE agents SET owner_user_id = NULL, owner_email = NULL WHERE owner_user_id = :id"
)


class AccountDeletionRepository:
    def __init__(self, db: AsyncSession) -> None:
        self.db = db

    async def peek_email(self, user_id: UUID) -> str | None:
        """The email without locking the row; None when absent."""
        return (await self.db.execute(_PEEK_USER, {"id": user_id})).scalar_one_or_none()

    async def lock_email(self, user_id: UUID) -> str | None:
        """Lock the user row until the transaction ends; its email, or None when absent."""
        return (await self.db.execute(_LOCK_USER, {"id": user_id})).scalar_one_or_none()

    async def has_pending_money(self, user_id: UUID) -> bool:
        return bool((await self.db.execute(_PENDING, {"id": user_id})).scalar())

    async def anonymise(self, user_id: UUID, email: str) -> None:
        await self.db.execute(_ANONYMISE, {"id": user_id, "email": email})
        await self.db.execute(_ORPHAN_AGENTS, {"id": user_id})
        for table in _SENDER_NAME_TABLES:
            await self.db.execute(
                text(f"UPDATE {table} SET human_name = 'Deleted user' WHERE sender_user_id = :id"),
                {"id": user_id},
            )
