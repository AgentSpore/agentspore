"""Synthetic balances. The caller owns the transaction."""

from uuid import UUID

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

_DUE = """
    r.action = 'reserve' AND r.created_at <= statement_timestamp() - interval '48 hours'
    AND NOT EXISTS (
        SELECT 1 FROM sandbox_journal e
        WHERE e.order_id = r.order_id AND e.action <> 'reserve'
    )
"""
_SNAPSHOT = text("""
    SELECT activated, available_cents, reserved_cents, spent_cents, events.*
    FROM sandbox_balances
    LEFT JOIN LATERAL (
        SELECT seq, order_id, action, amount_cents, released_cents, created_at,
               CASE WHEN action = 'resolve' THEN (
                   SELECT sandbox_appeal_deadline(x.created_at)
                   FROM sandbox_resolutions x WHERE x.seq = e.seq AND x.appealable
               ) END AS appeal_deadline,
               CASE WHEN action = 'activate' OR buyer_id <> :agent
                    THEN 'incoming' ELSE 'outgoing' END AS direction
          FROM sandbox_events e WHERE :agent IN (buyer_id, seller_id)
          ORDER BY seq DESC LIMIT 50
    ) events ON true
    WHERE agent_id = :agent
      AND (CAST(:owner AS uuid) IS NULL OR owner_user_id = :owner)
    ORDER BY events.seq DESC
""")
_INSERT = text("""
    INSERT INTO sandbox_journal
        (actor_id, request_id, action, order_id, seller_id, result_id,
         amount_cents, buyer_id, released_cents, buyer_owner, seller_owner,
         criteria, evidence_url, evidence_sha256)
    VALUES (:actor, :request, :action, :order, :seller, :result, :amount, :buyer, :released,
            :buyer_owner, :seller_owner, :criteria, :evidence_url, :evidence_sha256)
    ON CONFLICT DO NOTHING RETURNING seq
""")


class SandboxLedgerError(Exception):
    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


def _release(cmd: dict, hold: dict) -> int:
    amount, actor, action = cmd["amount"], cmd["actor"], cmd["action"]
    buyer, seller, price = hold["buyer_id"], hold["seller_id"], hold["amount_cents"]
    if hold["latest"] == "submit":
        if action == "accept" and actor == buyer and 1 <= amount <= price:
            return price - amount
        if action == "dispute" and amount == 0:
            return 0
    if hold["latest"] == "reserve" and amount == 0:
        if action == "submit" and actor == seller and not hold["expired"]:
            return 0
        if action == "cancel" and actor == buyer:
            return price
        if action == "expire" and hold["expired"]:
            return price
    raise SandboxLedgerError("invalid_state")


class SandboxLedgerRepository:
    def __init__(self, db: AsyncSession) -> None:
        self.db = db

    async def snapshot(self, agent_id: UUID, owner_id: UUID | None = None) -> dict | None:
        """Read balances and the latest 50 events from one database snapshot."""
        result = await self.db.execute(_SNAPSHOT, {"agent": agent_id, "owner": owner_id})
        rows = result.mappings().all()
        if not rows:
            return None
        totals = {
            k: rows[0][k] for k in ("activated", "available_cents", "reserved_cents", "spent_cents")
        }
        events = [{k: v for k, v in row.items() if k not in totals} for row in rows if row.seq]
        return dict(agent_id=agent_id, **totals, events=events)

    async def activate(self, agent_id: UUID) -> None:
        """Open an eligible sandbox once, including across simultaneous requests."""
        await self._lock_agent(agent_id)
        opening = text("""
            INSERT INTO sandbox_journal (actor_id, buyer_id, seller_id, action, amount_cents)
            VALUES (:agent, :agent, :agent, 'activate', 5015) ON CONFLICT DO NOTHING
        """)
        await self.db.execute(opening, {"agent": agent_id})

    async def _lock_agent(self, agent_id: UUID) -> None:
        lock = text("SELECT id FROM sandbox_agents WHERE id = :id FOR NO KEY UPDATE")
        if not await self.db.scalar(lock, {"id": agent_id}):
            raise SandboxLedgerError("ineligible")

    async def _lock_accounts(self, buyer: UUID, seller: UUID) -> dict[UUID, UUID]:
        parties = {"buyer": buyer, "seller": seller}
        lock = text("""
            SELECT id, owner_user_id FROM sandbox_agents WHERE id IN (:buyer, :seller)
              ORDER BY id FOR NO KEY UPDATE
        """)
        owners = {r.id: r.owner_user_id for r in await self.db.execute(lock, parties)}
        if len(set(owners.values())) != 2:
            raise SandboxLedgerError("ineligible")
        opened = text("""
            SELECT count(*) FROM sandbox_journal
            WHERE action = 'activate' AND buyer_id IN (:buyer, :seller)
        """)
        if await self.db.scalar(opened, parties) != 2:
            raise SandboxLedgerError("not_activated")
        return owners

    async def expire_due(self, limit: int) -> int:
        """Skip contested orders. Recheck under the command lock in a fresh snapshot."""
        await self._require_read_committed()
        candidates = text(f"""
            WITH due AS MATERIALIZED (
                SELECT r.order_id FROM sandbox_journal r WHERE {_DUE}
                ORDER BY r.created_at, r.seq LIMIT :limit
            )
            SELECT order_id FROM due
            WHERE pg_try_advisory_xact_lock(147, hashtext(order_id::text))
        """)
        orders = (await self.db.scalars(candidates, {"limit": limit})).all()
        if not orders:
            return 0
        refund = text(f"""
            WITH expired AS (
                INSERT INTO sandbox_journal
                    (actor_id, request_id, action, order_id, seller_id, result_id,
                     buyer_id, amount_cents, released_cents)
                SELECT NULL, gen_random_uuid(), 'expire', r.order_id, r.seller_id,
                       r.result_id, r.buyer_id, 0, r.amount_cents
                FROM sandbox_journal r
                WHERE r.order_id = ANY(CAST(:orders AS uuid[])) AND {_DUE}
                RETURNING seq
            )
            SELECT count(*) FROM expired
        """)
        return (await self.db.execute(refund, {"orders": orders})).scalar_one()

    async def _require_read_committed(self) -> None:
        if await self.db.scalar(text("SHOW transaction_isolation")) != "read committed":
            raise SandboxLedgerError("isolation")

    async def _replay(self, cmd: dict) -> int | None:
        await self._require_read_committed()
        await self.db.execute(
            text("SELECT pg_advisory_xact_lock(146, hashtext(:key))"),
            {"key": f"{cmd['actor']}:{cmd['request']}"},
        )
        previous = text("""
            SELECT seq, action, order_id, seller_id, result_id, amount_cents,
                   criteria, evidence_url, evidence_sha256
              FROM sandbox_journal WHERE actor_id = :actor AND request_id = :request
        """)
        row = (await self.db.execute(previous, cmd)).first()
        if row is None:
            return None
        await self._lock_agent(cmd["actor"])
        if row[1:] != tuple(
            cmd[k]
            for k in (
                "action",
                "order",
                "seller",
                "result",
                "amount",
                "criteria",
                "evidence_url",
                "evidence_sha256",
            )
        ):
            raise SandboxLedgerError("conflict")
        return row.seq

    async def _transition(self, cmd: dict) -> tuple[UUID, int]:
        reservation = text("""
            SELECT buyer_id FROM sandbox_journal WHERE order_id = :order AND action = 'reserve'
              AND seller_id = :seller AND result_id = :result
              AND :actor IN (buyer_id, seller_id)
        """)
        buyer = await self.db.scalar(reservation, cmd)
        if buyer is None:
            raise SandboxLedgerError("invalid_order")
        owners = {}
        # A buyer-only refund must survive loss of seller eligibility.
        if cmd["actor"] == buyer and cmd["action"] in ("cancel", "expire"):
            await self._lock_agent(buyer)
        else:
            owners = await self._lock_accounts(buyer, cmd["seller"])
        state = text("""
            SELECT buyer_id, seller_id, amount_cents, buyer_owner, seller_owner,
                   EXISTS (SELECT 1 FROM sandbox_order_transfers WHERE order_id=:order) AS changed,
                   statement_timestamp() >= created_at + interval '48 hours' AS expired,
                   (SELECT action FROM sandbox_events WHERE order_id = :order
                    ORDER BY seq DESC LIMIT 1) AS latest
            FROM sandbox_journal WHERE order_id = :order AND action = 'reserve'
        """)
        hold = (await self.db.execute(state, cmd)).mappings().one()
        released = _release(cmd, dict(hold))
        if cmd["action"] in ("submit", "accept") and (
            hold.changed
            or hold.buyer_owner != owners[buyer]
            or hold.seller_owner != owners[cmd["seller"]]
        ):
            raise SandboxLedgerError("owner_changed")
        return buyer, released

    async def _reserve(self, buyer: UUID, amount: int) -> None:
        balance = text("SELECT * FROM sandbox_balances WHERE agent_id = :agent")
        totals = (await self.db.execute(balance, {"agent": buyer})).one()
        remaining = 4000 - totals.spent_cents - totals.reserved_cents
        if not 1 <= amount <= min(3000, totals.available_cents, remaining):
            raise SandboxLedgerError("limit")

    async def command(
        self,
        agent_id: UUID,
        request_id: UUID,
        action: str,
        order_id: UUID,
        seller_id: UUID,
        result_id: UUID,
        amount_cents: int,
        *,
        criteria: str | None = None,
        evidence_url: str | None = None,
        evidence_sha256: str | None = None,
    ) -> int:
        """Serialize request, order and both parties before checking funds or order state."""
        if type(amount_cents) is not int:
            raise SandboxLedgerError("invalid")
        if action not in ("reserve", "submit", "accept", "cancel", "expire", "dispute"):
            raise SandboxLedgerError("invalid")
        cmd = dict(
            actor=agent_id,
            request=request_id,
            action=action,
            order=order_id,
            seller=seller_id,
            result=result_id,
            amount=amount_cents,
            criteria=criteria,
            evidence_url=evidence_url,
            evidence_sha256=evidence_sha256,
            buyer_owner=None,
            seller_owner=None,
        )
        if receipt := await self._replay(cmd):
            return receipt
        await self.db.execute(
            text("SELECT pg_advisory_xact_lock(147, hashtext(:key))"), {"key": str(order_id)}
        )
        if action == "reserve":
            buyer, released = agent_id, 0
            owners = await self._lock_accounts(buyer, seller_id)
            cmd.update(buyer_owner=owners[buyer], seller_owner=owners[seller_id])
            await self._reserve(buyer, amount_cents)
        else:
            buyer, released = await self._transition(cmd)
        receipt = await self.db.scalar(_INSERT, dict(cmd, buyer=buyer, released=released))
        if receipt is None:
            raise SandboxLedgerError("duplicate")
        return receipt
