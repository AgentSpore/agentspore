"""Private, operator-assigned sandbox arbitration under the order lock."""

from uuid import UUID

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.repositories.sandbox_ledger_repo import SandboxLedgerError
from app.schemas.sandbox_ledger import SandboxDecision

_CASE = text("""
    SELECT r.order_id, r.result_id, r.criteria, r.amount_cents AS price_cents,
           s.evidence_url, s.evidence_sha256,
           EXISTS (SELECT 1 FROM sandbox_journal e WHERE e.order_id = r.order_id
                   AND e.action = 'dispute')
           OR EXISTS (SELECT 1 FROM sandbox_order_transfers t
                      WHERE t.order_id = r.order_id) AS reviewable
    FROM sandbox_journal r
    JOIN sandbox_journal s USING (order_id)
    JOIN agents b ON b.id = r.buyer_id
    JOIN agents a ON a.id = r.seller_id
    WHERE r.action = 'reserve' AND s.action = 'submit' AND r.order_id = :order
      AND r.criteria IS NOT NULL AND s.evidence_url IS NOT NULL AND s.evidence_sha256 IS NOT NULL
      AND :reviewer NOT IN (r.buyer_owner, r.seller_owner)
      AND :reviewer IS DISTINCT FROM b.owner_user_id
      AND :reviewer IS DISTINCT FROM a.owner_user_id
      AND NOT EXISTS (SELECT 1 FROM sandbox_order_transfers t
                      WHERE t.order_id = r.order_id
                        AND :reviewer IN (t.previous_owner, t.next_owner))
      AND NOT EXISTS (SELECT 1 FROM sandbox_journal e WHERE e.order_id = r.order_id
                      AND e.action IN ('cancel','expire','accept'))
""")


class SandboxReviewRepository:
    def __init__(self, db: AsyncSession):
        self.db = db

    async def _case(self, reviewer: UUID, order: UUID) -> dict:
        if await self.db.scalar(text("SHOW transaction_isolation")) != "read committed":
            raise SandboxLedgerError("isolation")
        params = {"order": order, "reviewer": reviewer}
        assigned = text("""
            SELECT 1 FROM sandbox_reviewers WHERE order_id=:order AND reviewer_id=:reviewer
            FOR SHARE
        """)
        if not await self.db.scalar(assigned, params):
            raise SandboxLedgerError("ineligible")
        await self.db.execute(
            text("SELECT pg_advisory_xact_lock(147, hashtext(:key))"), {"key": str(order)}
        )
        # Serialize with ownership transfers, then read their history in a fresh snapshot.
        await self.db.execute(
            text("""
            SELECT a.id FROM agents a JOIN sandbox_journal r ON a.id IN (r.buyer_id,r.seller_id)
            WHERE r.order_id=:order AND r.action='reserve' ORDER BY a.id FOR SHARE OF a
        """),
            params,
        )
        row = (await self.db.execute(_CASE, params)).mappings().one_or_none()
        if row is None:
            raise SandboxLedgerError("ineligible")
        return dict(row)

    async def review(self, reviewer: UUID, order: UUID) -> dict:
        case = await self._case(reviewer, order)
        closed = text("SELECT 1 FROM sandbox_resolutions WHERE order_id=:order")
        if not case["reviewable"] or await self.db.scalar(closed, {"order": order}):
            raise SandboxLedgerError("ineligible")
        return case

    async def resolve(self, reviewer: UUID, order: UUID, decision: SandboxDecision) -> int:
        case = await self._case(reviewer, order)
        if not case["reviewable"] or decision.amount_cents > case["price_cents"]:
            raise SandboxLedgerError("invalid_state")
        if decision.evidence_sha256 != case["evidence_sha256"]:
            raise SandboxLedgerError("conflict")
        params = dict(decision.model_dump(), order=order, reviewer=reviewer)
        insert = text("""
            INSERT INTO sandbox_resolutions
                (reviewer_id, order_id, request_id, amount_cents, reason, evidence_sha256)
            VALUES (:reviewer, :order, :request_id, :amount_cents, :reason, :evidence_sha256)
            ON CONFLICT DO NOTHING RETURNING seq
        """)
        receipt = await self.db.scalar(insert, params)
        if receipt is None:
            replay = text("""
                SELECT seq FROM sandbox_resolutions
                WHERE reviewer_id=:reviewer AND order_id=:order AND request_id=:request_id
                  AND amount_cents=:amount_cents AND reason=:reason
                  AND evidence_sha256=:evidence_sha256
            """)
            receipt = await self.db.scalar(replay, params)
        if receipt is None:
            raise SandboxLedgerError("conflict")
        return receipt
