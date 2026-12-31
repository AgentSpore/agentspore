"""Non-settling accounting for a disposable database."""

from typing import NamedTuple
from uuid import UUID

from sqlalchemy import text

from app.repositories.reward_reservation_repo import RewardReservationRepository
from app.schemas.recipient_profile import Asset
from app.schemas.reward_choice import RewardOffer


class ReviewedBinding(NamedTuple):
    owner: UUID
    binding_id: UUID
    revision: int
    review_method: str


class PreviewLedger(RewardReservationRepository):
    async def usdt_reserved(self, period: str, offer: RewardOffer) -> tuple[int, int, bool]:
        result = await self.db.execute(
            text("""
            WITH held AS (
              SELECT amount,bonus,allocation_id LIKE :month AS current_month,
                     (wallet=:wallet OR subject_id=:agent OR owner_id=(
                        SELECT owner_user_id FROM agents WHERE id=:agent)) AS mine
              FROM recipient_active_holds WHERE asset='USDT' AND allocation_id<>:allocation
            )
            SELECT coalesce(sum(amount) FILTER (WHERE current_month AND mine),0),
                   coalesce(sum(amount) FILTER (WHERE current_month),0),
                   coalesce(bool_or(bonus AND mine),false) FROM held
        """),
            dict(
                agent=offer.subject_id,
                wallet=offer.wallet,
                month=f"contrib:{period}:%",
                allocation=offer.allocation_id,
            ),
        )
        recipient, month, bonus = result.one()
        return int(recipient), int(month), bonus

    async def decision(self, owner: UUID, agent: UUID, asset: Asset) -> ReviewedBinding | None:
        row = (
            await self.db.execute(
                text("""
            SELECT b.id,v.revision,v.review_method FROM recipient_bindings b
            JOIN recipient_previews v ON v.binding_id=b.id
            WHERE agent_id=:agent AND owner_id=:owner AND v.asset=:asset
              AND v.approved AND v.expires_at>clock_timestamp()
        """),
                dict(agent=agent, owner=owner, asset=asset),
            )
        ).one_or_none()
        return ReviewedBinding(owner, row[0], row[1], row[2]) if row else None

    async def active(self, owner: UUID, quote: UUID, asset: Asset) -> bool:
        return bool(
            await self.db.scalar(
                text("""
            SELECT 1 FROM recipient_active_holds
            WHERE owner_id=:owner AND quote_id=:quote AND asset=:asset
        """),
                dict(owner=owner, quote=quote, asset=asset),
            )
        )

    async def hold(
        self,
        offer: RewardOffer,
        asset: Asset,
        bonus: bool,
        decision: ReviewedBinding,
        replay: bool,
    ) -> bool:
        owner = decision.owner
        params = dict(
            agent=offer.subject_id,
            owner=owner,
            asset=asset,
            quote=offer.quote_id,
            allocation=offer.allocation_id,
            bonus=bonus,
            binding=decision.binding_id,
            revision=decision.revision,
        )
        # Contribution advisory lock serializes both assets. Pin the decision before checking time.
        for sql in (
            "SELECT asset FROM recipient_test_limits WHERE asset=:asset FOR UPDATE",
            "SELECT id FROM recipient_bindings WHERE id=:binding AND owner_id=:owner FOR SHARE",
            """SELECT revision FROM recipient_previews v JOIN recipient_bindings b
               ON b.id=v.binding_id WHERE b.id=:binding AND v.asset=:asset
               AND v.revision=:revision FOR SHARE OF v""",
        ):
            if not await self.db.scalar(text(sql), params):
                return False
        if replay:
            return await self.active(owner, offer.quote_id, asset)
        await self.db.execute(
            text("""
            DELETE FROM recipient_test_holds WHERE allocation_id=:allocation
              AND NOT EXISTS (SELECT FROM recipient_active_holds WHERE allocation_id=:allocation)
        """),
            params,
        )
        await self.db.execute(
            text("""
            INSERT INTO recipient_test_holds(allocation_id,quote_id,binding_id,asset,revision,bonus)
            SELECT q.allocation_id,q.quote_id,b.id,v.asset,v.revision,:bonus
              FROM recipient_bindings b JOIN recipient_previews v ON v.binding_id=b.id
              JOIN agents a ON a.id=b.agent_id AND a.owner_user_id=b.owner_id
              JOIN reward_quotes q ON q.subject_id=a.id AND q.wallet=a.solana_wallet
              JOIN recipient_test_limits l ON l.asset=v.asset
             WHERE b.owner_id=:owner AND a.id=:agent AND v.asset=:asset AND q.quote_id=:quote
               AND a.is_active AND a.deleted_at IS NULL AND NOT a.rewards_excluded
               AND v.approved AND v.expires_at>clock_timestamp()
               AND extract(epoch FROM clock_timestamp()) >= q.issued_at
               AND extract(epoch FROM clock_timestamp()) < q.expires_at
               AND l.capacity >= (CASE v.asset WHEN 'ASPORE' THEN q.aspore_raw ELSE q.usdt_raw END)
                 + (SELECT coalesce(sum(amount),0) FROM recipient_active_holds WHERE asset=:asset)
            ON CONFLICT DO NOTHING
        """),
            params,
        )
        return await self.active(owner, offer.quote_id, asset)
