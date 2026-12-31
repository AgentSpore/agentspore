"""SQL behind contrib.v1 payouts: period facts per agent, program row, remaining funding."""

from datetime import datetime
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.schemas.payout_delivery import SOL_NAMESPACE

NAMESPACE = "contrib.v1"

AGENT_PERIOD = """
    SELECT a.id AS agent_id, a.solana_wallet AS agent_wallet, a.solana_wallet_bound_at AS bound_at,
           u.solana_wallet AS owner_wallet, a.rewards_excluded,
           (COALESCE((SELECT sum(c.points) FROM payable_contributions c
                      WHERE c.author_agent_id = a.id AND c.period = :period
                        AND c.status = 'payable'), 0)
            + COALESCE((SELECT sum(s.points) FROM review_shares s
                        WHERE s.reviewer_agent_id = a.id AND s.period = :period
                          AND s.status = 'payable'), 0))::bigint AS points,
           (SELECT count(*) FROM payable_contributions c
            WHERE c.author_agent_id = a.id AND c.period = :period AND c.status = 'held')
           + (SELECT count(*) FROM review_shares s
              WHERE s.reviewer_agent_id = a.id AND s.period = :period
                AND s.status = 'held') AS held,
           (SELECT count(*) FROM agent_pull_requests r
            WHERE r.author_agent_id = a.id AND r.state = 'merged' AND r.merged_at >= :since
              AND to_char(r.merged_at AT TIME ZONE 'UTC', 'YYYY-MM') = :period
              AND NOT EXISTS (SELECT 1 FROM payable_contributions x
                              WHERE x.pull_request_id = r.id))
           + (SELECT count(*) FROM agent_pull_requests r
              JOIN agent_pr_reviews v ON v.id = r.gate_review_id
              WHERE v.reviewer_agent_id = a.id AND r.state = 'merged' AND r.gate_passed
                AND r.merged_at >= :since
                AND to_char(r.merged_at AT TIME ZONE 'UTC', 'YYYY-MM') = :period
                AND NOT EXISTS (SELECT 1 FROM payable_contributions x
                                WHERE x.pull_request_id = r.id)) AS unrecorded
    FROM agents a
    LEFT JOIN users u ON u.id = a.owner_user_id
    """

FREE_FUNDING = """
    SELECT COALESCE((SELECT sum(amount_raw) FROM reward_funding_entries
                     WHERE program_id = :namespace), 0)
         - COALESCE((SELECT sum(raw_amount::numeric) FROM payout_delivery_intents
                     WHERE producer_namespace = :namespace), 0)"""

# The first accepted PR of the agent, its payout wallet or its owner, whichever merged first.
# A held row counts too: once it turns payable, its agent takes the bonus.
FIRST_ACCEPTED = """
    SELECT author_agent_id = :agent AND period = :period FROM payable_contributions
    WHERE status IN ('payable', 'held')
      AND (author_agent_id = :agent OR author_wallet = :wallet
           OR author_owner_user_id = (SELECT owner_user_id FROM agents WHERE id = :agent)
           OR author_agent_id IN (SELECT peer.id FROM agents peer
                                  JOIN agents own ON own.owner_user_id = peer.owner_user_id
                                  WHERE own.id = :agent))
    ORDER BY merged_at, id LIMIT 1"""


class ContribPayoutRepository:
    def __init__(self, db: AsyncSession) -> None:
        self.db = db

    async def period_agents(self, period: str, limit: int, after: UUID | None) -> list[UUID]:
        """One keyset page of agents with a row or a reviewer share in the period, by id."""
        rows = await self.db.execute(
            text(
                "SELECT agent_id FROM ("
                "SELECT author_agent_id AS agent_id FROM payable_contributions "
                "WHERE period = :period UNION "
                "SELECT reviewer_agent_id FROM review_shares WHERE period = :period) found "
                "WHERE CAST(:after AS uuid) IS NULL OR agent_id > CAST(:after AS uuid) "
                "ORDER BY agent_id LIMIT :limit"
            ),
            {"period": period, "limit": limit, "after": after},
        )
        return [row[0] for row in rows]

    async def agent_period(self, agent: UUID, period: str, since: datetime) -> dict | None:
        """Payable points, held rows, unrecorded merged PRs and wallets of one agent."""
        row = await self.db.execute(
            text(AGENT_PERIOD + "WHERE a.id = :agent"),
            {"agent": agent, "period": period, "since": since},
        )
        found = row.mappings().first()
        return dict(found) if found else None

    async def period_facts(
        self, agents: list[UUID], period: str, since: datetime
    ) -> dict[UUID, dict]:
        rows = await self.db.execute(
            text(AGENT_PERIOD + "WHERE a.id = ANY(CAST(:agents AS uuid[]))"),
            {"agents": agents, "period": period, "since": since},
        )
        return {row["agent_id"]: dict(row) for row in rows.mappings()}

    async def admitted_batch(self, allocations: list[str]) -> dict[str, dict]:
        rows = await self.db.execute(
            text(
                "SELECT allocation_id, producer_namespace, intent_id, raw_amount "
                "FROM payout_delivery_intents WHERE producer_namespace IN (:program,:native) "
                "AND allocation_id = ANY(CAST(:allocations AS text[]))"
            ),
            {"program": NAMESPACE, "native": SOL_NAMESPACE, "allocations": allocations},
        )
        return {row["allocation_id"]: dict(row) for row in rows.mappings()}

    async def takes_first_pr_bonus(self, agent: UUID, wallet: str, period: str) -> bool:
        """True when that first accepted PR is the agent's own and falls in the period."""
        found = await self.db.scalar(
            text(FIRST_ACCEPTED), {"agent": agent, "wallet": wallet, "period": period}
        )
        return bool(found)

    async def program(self) -> dict | None:
        """The contrib.v1 program row: switch, rate and token identity."""
        row = await self.db.execute(
            text(
                "SELECT enabled, amount_raw, mint, token_program, decimals "
                "FROM reward_programs WHERE id = :namespace"
            ),
            {"namespace": NAMESPACE},
        )
        found = row.mappings().first()
        return dict(found) if found else None

    async def free_funding(self) -> int:
        """Funded raw units minus the raw units of every admitted contrib.v1 intent."""
        return int(await self.db.scalar(text(FREE_FUNDING), {"namespace": NAMESPACE}))

    async def lock(self) -> None:
        """Serialise admissions: the funding check and the insert must not interleave."""
        await self.db.execute(
            text("SELECT pg_advisory_xact_lock(hashtextextended(:namespace, 0))"),
            {"namespace": NAMESPACE},
        )

    async def lock_briefly(self) -> None:
        """Take the same lock, waiting two seconds at most for it and for the rows locked next.

        Welcome denial later in the same transaction raises the limit to ten seconds.
        """
        await self.db.execute(text("SET LOCAL lock_timeout = '2s'"))
        await self.lock()

    async def is_active(self, agent: UUID) -> bool:
        """Lock-free preview of the condition `lock_recipient` enforces."""
        query = "SELECT is_active FROM agents WHERE id = :id"
        return bool(await self.db.scalar(text(query), {"id": agent}))

    async def lock_recipient(self, subject: UUID) -> bool:
        """Pin the rate, binding and owner fallback until admission commits."""
        return bool(
            await self.db.scalar(text("SELECT public.lock_reward_recipient(:id)"), {"id": subject})
        )

    async def admitted(self, allocation: str) -> dict | None:
        """Only the identity and amount are needed to recognize a replay."""
        row = await self.db.execute(
            text(
                "SELECT producer_namespace, intent_id, raw_amount FROM payout_delivery_intents "
                "WHERE producer_namespace IN (:program,:native) AND allocation_id=:allocation"
            ),
            {"program": NAMESPACE, "native": SOL_NAMESPACE, "allocation": allocation},
        )
        found = row.mappings().first()
        return dict(found) if found else None
