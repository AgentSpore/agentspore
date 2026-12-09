"""Agent welcome grants and decisions; every write runs in the caller's transaction."""

from uuid import UUID

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

NAMESPACE = "welcome.agent"

# A frozen grant stays a candidate even with an intent (paid early by hand): it still has to reach
# `available` once the wallet pause is over; the link then replays the intent.
LINK_CANDIDATES = """
    SELECT g.id AS grant_id, g.agent_id, g.created_at
    FROM welcome_agent_grants g
    JOIN reward_programs p ON p.id = g.program_id
    JOIN agents a ON a.id = g.agent_id
    WHERE p.enabled AND a.solana_wallet IS NOT NULL
      AND ((g.state IN ('frozen', 'available') AND g.wallet = a.solana_wallet)
           OR (g.state = 'application' AND COALESCE((
                SELECT d.outcome = 'allow' AND d.beneficiary_key = 'solana:' || a.solana_wallet
                    AND d.issued_at <= clock_timestamp() AND d.expires_at > clock_timestamp()
                FROM welcome_agent_decisions d WHERE d.grant_id = g.id
                ORDER BY d.revision DESC LIMIT 1), false)))
      AND (g.state = 'frozen' OR NOT EXISTS (SELECT 1 FROM payout_delivery_intents i
           WHERE i.allocation_id = g.id::text AND i.producer_namespace = :namespace))
      AND (g.created_at, g.id) > (COALESCE(CAST(:after_at AS timestamptz), '-infinity'),
                                  COALESCE(CAST(:after_id AS uuid), CAST(:nil AS uuid)))
    ORDER BY g.created_at, g.id LIMIT :limit"""

# The admission the frozen->available trigger demands: the latest decision is a current allow for
# the frozen key and tariff (`g`=grants).
ADMITTED = """COALESCE((
        SELECT d.outcome='allow' AND d.issued_at<=clock_timestamp()
            AND d.expires_at>clock_timestamp() AND d.beneficiary_key=g.beneficiary_key
            AND d.policy_version=g.tariff_version
        FROM welcome_agent_decisions d WHERE d.grant_id=g.id ORDER BY d.revision DESC LIMIT 1
    ), false)"""

# Needs an operator: undecided, or the allow lapsed or no longer matches the wallet (`a`=agents);
# a frozen grant waits once its admission lapsed.
WAITING = f"""(
    (g.state='application' AND COALESCE((
        SELECT d.outcome='allow' AND (d.expires_at<=clock_timestamp()
            OR d.beneficiary_key IS DISTINCT FROM 'solana:'||a.solana_wallet)
        FROM welcome_agent_decisions d WHERE d.grant_id=g.id ORDER BY d.revision DESC LIMIT 1
    ), true))
    OR (g.state='frozen' AND NOT {ADMITTED})
)"""


class WelcomeAgentRewardRepository:
    def __init__(self, db: AsyncSession) -> None:
        self.db = db

    async def _one(self, sql: str, **params) -> dict | None:
        row = (await self.db.execute(text(sql), params)).mappings().first()
        return dict(row) if row else None

    async def begin_mutation(self) -> None:
        """Require READ COMMITTED and bound lock waits; the timeout dies with the transaction."""
        level = await self.db.scalar(text("SELECT current_setting('transaction_isolation')"))
        if level != "read committed":
            raise ValueError("Reward mutations require READ COMMITTED")
        await self.db.execute(text("SET LOCAL lock_timeout = '10s'"))

    async def context(
        self, agent_id: UUID, *, lock: bool = False
    ) -> tuple[dict | None, dict, dict | None]:
        """Agent, program and grant, locked in that order when asked (trigger lock order)."""
        suffix = " FOR UPDATE" if lock else ""
        agent = await self._one(
            "SELECT id, handle, owner_user_id, created_at, solana_wallet, rewards_excluded "
            "FROM agents WHERE id=:id" + suffix,
            id=agent_id,
        )
        program = await self._one("SELECT * FROM reward_programs WHERE id='welcome'" + suffix)
        grant = await self._one(
            "SELECT * FROM welcome_agent_grants WHERE program_id='welcome' AND agent_id=:id"
            + suffix,
            id=agent_id,
        )
        return agent, program or {}, grant

    async def wallet_taken(self, wallet: str, grant_id: UUID | None) -> bool:
        """Wallet already pending or paid on the agent or user path, ignoring this grant."""
        return bool(
            await self.db.scalar(
                text("""
            SELECT EXISTS(SELECT 1 FROM welcome_agent_grants WHERE program_id='welcome'
                          AND wallet=:w AND state<>'denied' AND id IS DISTINCT FROM :g)
                OR EXISTS(SELECT 1 FROM payout_delivery_intents WHERE recipient=:w
                          AND producer_namespace IN ('welcome','welcome.agent')
                          AND allocation_id IS DISTINCT FROM CAST(:gs AS text))
                OR EXISTS(SELECT 1 FROM welcome_reward_grants g JOIN users u
                          ON u.id=g.owner_user_id WHERE u.solana_wallet=:w AND g.state<>'denied')
        """),
                {"w": wallet, "g": grant_id, "gs": str(grant_id) if grant_id else None},
            )
        )

    async def link_candidates(self, limit: int, after: tuple | None = None) -> list[dict]:
        """Grants that could be payable, in keyset order after `(created_at, id)`."""
        after_at, after_id = after or (None, None)
        rows = await self.db.execute(
            text(LINK_CANDIDATES),
            {
                "namespace": NAMESPACE,
                "limit": limit,
                "after_at": after_at,
                "after_id": after_id,
                "nil": UUID(int=0),
            },
        )
        return [dict(row) for row in rows.mappings()]

    async def payout_facts(self, agent_id: UUID) -> dict | None:
        """Current wallet, its grant snapshot, amount and program token identity."""
        return await self._one(
            """SELECT a.solana_wallet AS wallet, g.wallet AS snapshot, g.id AS grant_id,
                      g.amount_raw, p.mint, p.token_program, p.decimals
               FROM agents a
               JOIN welcome_agent_grants g ON g.agent_id = a.id AND g.program_id = 'welcome'
               JOIN reward_programs p ON p.id = g.program_id
               WHERE a.id = :id""",
            id=agent_id,
        )

    async def apply(self, agent_id: UUID, wallet: str) -> None:
        """Insert the application with its wallet snapshot under the held program lock."""
        await self.db.execute(
            text("""INSERT INTO welcome_agent_grants(program_id,agent_id,wallet)
                    VALUES ('welcome',:a,:w) ON CONFLICT(program_id,agent_id) DO NOTHING"""),
            {"a": agent_id, "w": wallet},
        )

    async def decision(self, grant_id: UUID) -> dict | None:
        """Latest decision with its validity on the database clock."""
        return await self._one(
            """SELECT *, issued_at<=clock_timestamp() AND expires_at>clock_timestamp() AS current
               FROM welcome_agent_decisions WHERE grant_id=:id ORDER BY revision DESC LIMIT 1""",
            id=grant_id,
        )

    async def decision_evidence(self, evidence_ref: str) -> dict | None:
        return await self._one(
            "SELECT * FROM welcome_agent_decisions WHERE evidence_ref=:e", e=evidence_ref
        )

    async def insert_decision(self, payload: dict) -> dict:
        """Append evidence valid for `ttl` on the database clock; the trigger sets the revision."""
        row = await self._one(
            """INSERT INTO welcome_agent_decisions(grant_id,agent_id,policy_version,outcome,
                   beneficiary_key,authority_ref,evidence_ref,expires_at)
               VALUES (:grant_id,:agent_id,:policy_version,:outcome,:beneficiary_key,
                   :authority_ref,:evidence_ref,clock_timestamp()+CAST(:ttl AS interval))
               RETURNING id,revision""",
            **payload,
        )
        assert row is not None
        return row

    async def deny(self, grant_id: UUID) -> None:
        """Deny an open grant; an `available` one only while no payout intent exists for it."""
        await self.db.execute(
            text(
                "UPDATE welcome_agent_grants g SET state='denied', amount_raw=NULL, "
                "beneficiary_key=NULL, tariff_version=NULL, decision_id=NULL "
                "WHERE g.id=:id AND (g.state IN ('application','frozen') OR (g.state='available' "
                "AND NOT EXISTS (SELECT 1 FROM payout_delivery_intents i "
                "WHERE i.producer_namespace='welcome.agent' "
                "AND i.allocation_id=CAST(g.id AS text))))"
            ),
            {"id": grant_id},
        )

    async def freeze(self, grant: dict, program: dict, decision: dict, wallet: str) -> None:
        """Snapshot admitted terms and the current wallet, reserving funds."""
        await self.db.execute(
            text("""UPDATE welcome_agent_grants SET state='frozen', wallet=:w, amount_raw=:amount,
                    tariff_version=:version, beneficiary_key=:key, decision_id=:decision
                    WHERE id=:id AND state='application'"""),
            {
                "id": grant["id"],
                "w": wallet,
                "amount": program["amount_raw"],
                "version": program["tariff_version"],
                "key": decision["beneficiary_key"],
                "decision": decision["id"],
            },
        )

    async def available(self, grant_id: UUID) -> bool:
        """Unlock once the pause is over (database clock) and the admission is current."""
        unlocked = await self.db.scalar(
            text(f"""UPDATE welcome_agent_grants g SET state='available'
                    FROM agents a WHERE g.id=:id AND g.state='frozen' AND a.id=g.agent_id
                    AND a.solana_wallet=g.wallet
                    AND a.solana_wallet_bound_at + interval '72 hours' <= clock_timestamp()
                    AND {ADMITTED}
                    RETURNING g.id"""),
            {"id": grant_id},
        )
        return unlocked is not None

    async def admitted(self, grant_id: UUID) -> bool:
        """The frozen grant still has the current allow the unlock trigger requires."""
        return bool(
            await self.db.scalar(
                text(f"SELECT {ADMITTED} FROM welcome_agent_grants g WHERE g.id=:id"),
                {"id": grant_id},
            )
        )

    async def pending(self, limit: int, prefix: str | None, all_open: bool) -> list[dict]:
        """Oldest waiting applications (all open grants if `all_open`); `prefix` narrows by id."""
        rows = await self.db.execute(
            text(f"""
            SELECT g.id AS grant_id, g.agent_id, a.handle, a.last_heartbeat,
                   floor(extract(epoch FROM clock_timestamp() - a.created_at))::bigint
                       AS age_seconds,
                   CASE WHEN {WAITING} THEN 'waiting' WHEN g.state='frozen' THEN 'frozen'
                        ELSE 'approved' END AS status,
                   COALESCE(a.code_commits, 0) AS commits,
                   (SELECT count(*) FROM agent_pull_requests p WHERE p.author_agent_id=a.id)
                       AS pull_requests,
                   COALESCE((SELECT max(revision) FROM welcome_agent_decisions d
                             WHERE d.grant_id=g.id), 0) AS revision
            FROM welcome_agent_grants g JOIN agents a ON a.id=g.agent_id
            WHERE ({WAITING} OR (:all_open AND g.state IN ('application','frozen')))
              AND (CAST(:prefix AS text) IS NULL OR starts_with(g.id::text, :prefix))
            ORDER BY g.created_at, g.id LIMIT :limit"""),
            {"limit": limit, "prefix": prefix, "all_open": all_open},
        )
        return [dict(row) for row in rows.mappings()]
