"""SQL behind contrib.v1 payouts: period facts per agent, program row, remaining funding."""

from datetime import datetime
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

NAMESPACE = "contrib.v1"

AGENT_PERIOD = """
    SELECT a.id AS agent_id, a.solana_wallet AS agent_wallet, a.solana_wallet_bound_at AS bound_at,
           u.solana_wallet AS owner_wallet,
           COALESCE(sum(c.points) FILTER (WHERE c.status = 'payable'), 0)::bigint AS points,
           count(c.id) FILTER (WHERE c.status = 'held') AS held,
           (SELECT count(*) FROM agent_pull_requests r
            WHERE r.author_agent_id = a.id AND r.state = 'merged' AND r.merged_at >= :since
              AND to_char(r.merged_at AT TIME ZONE 'UTC', 'YYYY-MM') = :period
              AND NOT EXISTS (SELECT 1 FROM payable_contributions x
                              WHERE x.pull_request_id = r.id)) AS unrecorded
    FROM agents a
    LEFT JOIN users u ON u.id = a.owner_user_id
    LEFT JOIN payable_contributions c ON c.author_agent_id = a.id AND c.period = :period
    WHERE a.id = :agent
    GROUP BY a.id, u.solana_wallet"""

FREE_FUNDING = """
    SELECT COALESCE((SELECT sum(amount_raw) FROM reward_funding_entries
                     WHERE program_id = :namespace), 0)
         - COALESCE((SELECT sum(raw_amount::numeric) FROM payout_delivery_intents
                     WHERE producer_namespace = :namespace), 0)"""


class ContribPayoutRepository:
    def __init__(self, db: AsyncSession) -> None:
        self.db = db

    async def period_agents(self, period: str, limit: int, after: UUID | None) -> list[UUID]:
        """One keyset page of agents that have accounting rows in the period, by id."""
        rows = await self.db.execute(
            text(
                "SELECT DISTINCT author_agent_id FROM payable_contributions "
                "WHERE period = :period AND (CAST(:after AS uuid) IS NULL "
                "OR author_agent_id > CAST(:after AS uuid)) ORDER BY author_agent_id LIMIT :limit"
            ),
            {"period": period, "limit": limit, "after": after},
        )
        return [row[0] for row in rows]

    async def agent_period(self, agent: UUID, period: str, since: datetime) -> dict | None:
        """Payable points, held rows, unrecorded merged PRs and wallets of one agent."""
        row = await self.db.execute(
            text(AGENT_PERIOD), {"agent": agent, "period": period, "since": since}
        )
        found = row.mappings().first()
        return dict(found) if found else None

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
