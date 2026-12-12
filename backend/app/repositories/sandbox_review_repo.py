"""Private, operator-assigned sandbox arbitration under the order lock."""

from uuid import UUID

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.repositories.sandbox_ledger_repo import SandboxLedgerError
from app.schemas.sandbox_ledger import SandboxDecision

# Use the same assignment, ownership and state checks for listing and opening.
_ELIGIBLE = """
    FROM sandbox_journal r
    JOIN sandbox_journal s USING (order_id)
    JOIN agents b ON b.id = r.buyer_id
    JOIN agents a ON a.id = r.seller_id
    JOIN sandbox_reviewers v ON v.order_id = r.order_id AND v.reviewer_id = :reviewer
    LEFT JOIN sandbox_journal d ON d.order_id = r.order_id AND d.action = 'dispute'
    LEFT JOIN LATERAL (
        SELECT min(greatest(t.changed_at, s.created_at)) AS changed_at
        FROM sandbox_order_transfers t WHERE t.order_id = r.order_id
    ) transfer ON true
    WHERE r.action = 'reserve' AND s.action = 'submit'
      AND r.criteria IS NOT NULL AND s.evidence_url IS NOT NULL AND s.evidence_sha256 IS NOT NULL
      AND :reviewer NOT IN (r.buyer_owner, r.seller_owner)
      AND :reviewer IS DISTINCT FROM b.owner_user_id
      AND :reviewer IS DISTINCT FROM a.owner_user_id
      AND NOT EXISTS (SELECT 1 FROM sandbox_order_transfers t
                      WHERE t.order_id = r.order_id
                        AND :reviewer IN (t.previous_owner, t.next_owner))
      AND NOT EXISTS (SELECT 1 FROM sandbox_journal e WHERE e.order_id = r.order_id
                      AND e.action IN ('cancel','expire','accept'))
"""
_CASE = text(f"""
    SELECT r.order_id, r.result_id, r.criteria, r.amount_cents AS price_cents,
           s.evidence_url, s.evidence_sha256,
           least(d.created_at, transfer.changed_at) IS NOT NULL AS reviewable
    {_ELIGIBLE} AND r.order_id = :order
""")
_INBOX = text(f"""
    WITH pending AS (
        SELECT r.order_id, r.amount_cents AS price_cents,
               least(d.created_at, transfer.changed_at) AS opened_at
        {_ELIGIBLE}
          AND least(d.created_at, transfer.changed_at) IS NOT NULL
          AND NOT EXISTS (SELECT 1 FROM sandbox_resolutions x WHERE x.order_id = r.order_id)
    ), page AS (
        SELECT *, opened_at + make_interval(hours => :hours) AS target_at
        FROM pending ORDER BY opened_at, order_id LIMIT :limit OFFSET :offset
    )
    SELECT total, page.*, statement_timestamp() >= target_at AS overdue
    FROM (SELECT count(*) AS total FROM pending) AS counts
    LEFT JOIN page ON true ORDER BY opened_at, order_id
""")


class SandboxReviewRepository:
    def __init__(self, db: AsyncSession):
        self.db = db

    async def inbox(
        self, reviewer: UUID, limit: int, offset: int, hours: int
    ) -> tuple[list[dict], int]:
        """One snapshot covers the requested page and total, even past the last item."""
        params = {"reviewer": reviewer, "limit": limit, "offset": offset, "hours": hours}
        rows = (await self.db.execute(_INBOX, params)).mappings().all()
        return [dict(row) for row in rows if row.order_id is not None], rows[0].total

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
