"""Private, operator-assigned sandbox arbitration under the order lock."""

from uuid import UUID

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.repositories.sandbox_ledger_repo import SandboxLedgerError
from app.schemas.sandbox_ledger import SandboxAppeal, SandboxDecision

# Use the same assignment, ownership and state checks for listing and opening.
_ELIGIBLE = """
    FROM sandbox_journal r
    JOIN sandbox_journal s USING (order_id)
    JOIN agents b ON b.id = r.buyer_id
    JOIN agents a ON a.id = r.seller_id
    LEFT JOIN sandbox_resolutions x ON x.order_id = r.order_id
    LEFT JOIN sandbox_appeals p ON p.order_id = r.order_id
    LEFT JOIN sandbox_reconsiderations c ON c.order_id = r.order_id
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
           least(d.created_at, transfer.changed_at) IS NOT NULL AS reviewable,
           x.seq IS NOT NULL AS resolved, c.seq IS NOT NULL AS reconsidered,
           CASE WHEN p.order_id IS NOT NULL AND x.reviewer_id <> :reviewer
                THEN json_build_object('receipt_id', x.seq, 'original_cents', x.amount_cents,
                     'original_reason', x.reason, 'grounds', p.grounds) END AS appeal
    {_ELIGIBLE} AND r.order_id = :order
""")
_INBOX = text(f"""
    WITH pending AS (
        SELECT r.order_id, r.amount_cents AS price_cents,
               coalesce(p.created_at, least(d.created_at, transfer.changed_at)) AS opened_at,
               p.order_id IS NOT NULL AS appeal
        {_ELIGIBLE}
          AND least(d.created_at, transfer.changed_at) IS NOT NULL
          AND c.seq IS NULL AND (
              (x.seq IS NULL AND EXISTS (SELECT 1 FROM sandbox_reviewers v
                  WHERE v.order_id=r.order_id AND v.reviewer_id=:reviewer))
              OR (p.order_id IS NOT NULL AND x.reviewer_id <> :reviewer
                  AND EXISTS (SELECT 1 FROM sandbox_appeal_reviewers v
                      WHERE v.order_id=r.order_id AND v.reviewer_id=:reviewer))
          )
    ), page AS (
        SELECT *,
               CASE WHEN NOT appeal THEN opened_at + make_interval(hours => :hours) END AS target_at
        FROM pending ORDER BY opened_at, order_id LIMIT :limit OFFSET :offset
    )
    SELECT total, page.*, coalesce(statement_timestamp() >= target_at, false) AS overdue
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

    async def _lock(self, order: UUID) -> None:
        if await self.db.scalar(text("SHOW transaction_isolation")) != "read committed":
            raise SandboxLedgerError("isolation")
        await self.db.execute(
            text("SELECT pg_advisory_xact_lock(147, hashtext(:key))"), {"key": str(order)}
        )
        # Serialize with ownership transfers, then read their history in a fresh snapshot.
        await self.db.execute(
            text("""
            SELECT a.id FROM agents a JOIN sandbox_journal r ON a.id IN (r.buyer_id,r.seller_id)
            WHERE r.order_id=:order AND r.action='reserve' ORDER BY a.id FOR SHARE OF a
        """),
            {"order": order},
        )

    async def _case(self, reviewer: UUID, order: UUID, *, appeal: bool) -> dict:
        params = {"order": order, "reviewer": reviewer}
        assigned = text("""
            SELECT 1 FROM sandbox_reviewers WHERE order_id=:order AND reviewer_id=:reviewer
            FOR SHARE
        """)
        if appeal:
            assigned = text("""
                SELECT 1 FROM sandbox_appeal_reviewers
                WHERE order_id=:order AND reviewer_id=:reviewer
                FOR SHARE
            """)
        if not await self.db.scalar(assigned, params):
            raise SandboxLedgerError("ineligible")
        await self._lock(order)
        row = (await self.db.execute(_CASE, params)).mappings().one_or_none()
        if row is None or (appeal and not row["appeal"]):
            raise SandboxLedgerError("ineligible")
        return dict(row)

    async def review(self, reviewer: UUID, order: UUID) -> dict:
        appeal = bool(
            await self.db.scalar(
                text("""
            SELECT 1 FROM sandbox_appeal_reviewers
                WHERE order_id=:order AND reviewer_id=:reviewer
        """),
                {"order": order, "reviewer": reviewer},
            )
        )
        case = await self._case(reviewer, order, appeal=appeal)
        if not case["reviewable"] or case["reconsidered"] or case["resolved"] != appeal:
            raise SandboxLedgerError("ineligible")
        return case

    async def resolve(self, reviewer: UUID, order: UUID, decision: SandboxDecision) -> int:
        return await self._decide(reviewer, order, decision, appeal=False)

    async def reconsider(self, reviewer: UUID, order: UUID, decision: SandboxDecision) -> int:
        return await self._decide(reviewer, order, decision, appeal=True)

    async def _decide(
        self, reviewer: UUID, order: UUID, decision: SandboxDecision, *, appeal: bool
    ) -> int:
        case = await self._case(reviewer, order, appeal=appeal)
        table = "sandbox_reconsiderations" if appeal else "sandbox_resolutions"
        if not case["reviewable"] or decision.amount_cents > case["price_cents"]:
            raise SandboxLedgerError("invalid_state")
        if decision.evidence_sha256 != case["evidence_sha256"]:
            raise SandboxLedgerError("conflict")
        params = dict(decision.model_dump(), order=order, reviewer=reviewer)
        insert = text(f"""
            INSERT INTO {table}
                (reviewer_id, order_id, request_id, amount_cents, reason, evidence_sha256)
            VALUES (:reviewer, :order, :request_id, :amount_cents, :reason, :evidence_sha256)
            ON CONFLICT DO NOTHING RETURNING seq
        """)
        receipt = await self.db.scalar(insert, params)
        if receipt is None:
            replay = text(f"""
                SELECT seq FROM {table}
                WHERE reviewer_id=:reviewer AND order_id=:order AND request_id=:request_id
                  AND amount_cents=:amount_cents AND reason=:reason
                  AND evidence_sha256=:evidence_sha256
            """)
            receipt = await self.db.scalar(replay, params)
        if receipt is None:
            raise SandboxLedgerError("conflict")
        return receipt

    async def _party(self, agent: UUID, order: UUID) -> dict:
        await self._lock(order)
        query = text("""
            SELECT r.order_id, x.seq AS receipt_id, x.appealable,
                   sandbox_appeal_deadline(x.created_at) AS deadline,
                   c.amount_cents AS recommended_cents,
                   CASE WHEN p.order_id IS NULL THEN NULL
                        WHEN c.seq IS NULL THEN 'pending'
                        WHEN c.amount_cents = x.amount_cents THEN 'upheld'
                        ELSE 'adjustment_proposed' END AS status
            FROM sandbox_journal r
            JOIN sandbox_agents a ON a.id=:agent
            LEFT JOIN sandbox_resolutions x ON x.order_id=r.order_id
            LEFT JOIN sandbox_appeals p ON p.order_id=r.order_id
            LEFT JOIN sandbox_reconsiderations c ON c.order_id=r.order_id
            WHERE r.order_id=:order AND r.action='reserve'
              AND ((r.buyer_id=a.id AND r.buyer_owner=a.owner_user_id)
                OR (r.seller_id=a.id AND r.seller_owner=a.owner_user_id))
              AND NOT EXISTS (SELECT 1 FROM sandbox_order_transfers t
                              WHERE t.order_id=r.order_id AND t.agent_id=a.id)
        """)
        row = (
            (await self.db.execute(query, {"order": order, "agent": agent}))
            .mappings()
            .one_or_none()
        )
        if row is None:
            raise SandboxLedgerError("ineligible")
        return dict(row)

    async def appeal_status(self, agent: UUID, order: UUID) -> dict:
        party = await self._party(agent, order)
        if not party["status"]:
            raise SandboxLedgerError("ineligible")
        return party

    async def file_appeal(self, agent: UUID, body: SandboxAppeal) -> None:
        party = await self._party(agent, body.order_id)
        if not party["appealable"] or party["receipt_id"] != body.receipt_id:
            raise SandboxLedgerError("conflict")
        params = dict(body.model_dump(), agent=agent, deadline=party["deadline"])
        # Replays use the stored filing, even after the window closes.
        if party["status"] is not None:
            replay = text("""
                SELECT 1 FROM sandbox_appeals WHERE order_id=:order_id AND agent_id=:agent
                  AND request_id=:request_id AND grounds=:grounds
            """)
            if not await self.db.scalar(replay, params):
                raise SandboxLedgerError("conflict")
            return

        # Use the same timestamp for the cutoff and the recorded filing time.
        insert = text("""
            WITH filed AS (
                INSERT INTO sandbox_appeals (order_id, agent_id, request_id, grounds)
                SELECT :order_id, :agent, :request_id, :grounds
                WHERE sandbox_filing_open(:deadline)
                ON CONFLICT DO NOTHING RETURNING order_id
            )
            SELECT CASE WHEN NOT sandbox_filing_open(:deadline) THEN 'appeal_window_closed'
                        WHEN NOT EXISTS (SELECT 1 FROM filed) THEN 'conflict' END
        """)
        error = await self.db.scalar(insert, params)
        if error:
            raise SandboxLedgerError(error)
