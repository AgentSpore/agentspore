"""Turn a closed month of payable agent work into one payout intent per agent; never signs."""

from collections import Counter
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from uuid import UUID

from pydantic import ValidationError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.repositories.contrib_payout_repo import NAMESPACE, ContribPayoutRepository
from app.repositories.payout_delivery_repo import PayoutDeliveryRepository
from app.schemas.agent_wallet import PAYOUT_PAUSE
from app.schemas.payout_delivery import AllocationKey
from app.services.payable_contributions import D8_ENABLED_AT
from app.services.payout_destination import (
    ChainChecker,
    admit_and_commit,
    build_intent,
    run_summary,
)

CLOSE_DELAY = timedelta(days=7, hours=1)
MAX_AGENTS = 500


def utcnow() -> datetime:
    return datetime.now(UTC)


class ContribPayoutService:
    """Decides per agent and period; the recipient is computed at admission, never stored."""

    def __init__(
        self,
        session_factory: async_sessionmaker[AsyncSession],
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        self.session_factory = session_factory
        self.clock = clock or utcnow

    def _period_closed(self, period: str) -> bool:
        year, month = map(int, period.split("-"))
        following = datetime(year + month // 12, month % 12 + 1, 1, tzinfo=UTC)
        return self.clock() >= following + CLOSE_DELAY

    def _recipient(self, facts: dict) -> tuple[str | None, str | None]:
        """(refusal, wallet): the agent's own wallet after the pause, else the owner's."""
        if facts["agent_wallet"]:
            bound = facts["bound_at"]
            if bound is None or self.clock() < bound + PAYOUT_PAUSE:
                return "wallet_paused", None
            return None, facts["agent_wallet"]
        if facts["owner_wallet"]:
            return None, facts["owner_wallet"]
        return "no_wallet", None

    async def _decide(self, db: AsyncSession, period: str, agent: UUID) -> tuple[str | None, dict]:
        """Refusal reason (or None when payable) with the facts it was based on."""
        repo = ContribPayoutRepository(db)
        program = await repo.program()
        if not program or not program["enabled"]:
            return "program_disabled", {}
        key = AllocationKey(producer_namespace=NAMESPACE, allocation_id=f"contrib:{period}:{agent}")
        if existing := await PayoutDeliveryRepository(db).read(key):
            return "replayed", {"intent_id": str(existing["intent_id"])}
        facts = await repo.agent_period(agent, period, D8_ENABLED_AT)
        if facts is None:
            return "period_open", {"points": 0, "amount": 0}
        amount = facts["points"] * program["amount_raw"]
        shown = {"points": facts["points"], "amount": amount}
        if not self._period_closed(period) or facts["held"] or facts["unrecorded"]:
            return "period_open", shown
        if not facts["points"]:
            return "nothing_payable", shown
        refusal, wallet = self._recipient(facts)
        if refusal is None and amount > await repo.free_funding():
            refusal = "unfunded"
        return refusal, shown | {"wallet": wallet, "program": program, "key": key}

    async def listing(self, period: str) -> list[dict]:
        """Read-only view per agent: points, amount and the refusal reason; no addresses."""
        rows = []
        async with self.session_factory() as db:
            try:
                for agent in await ContribPayoutRepository(db).period_agents(period, MAX_AGENTS):
                    reason, facts = await self._decide(db, period, agent)
                    rows.append(
                        {
                            "agent_id": str(agent),
                            "points": facts.get("points", 0),
                            "amount_raw": facts.get("amount", 0),
                            "status": reason or "ready",
                        }
                    )
            finally:
                await db.rollback()
        return rows

    async def _precheck(self, period: str, agent: UUID, chain: ChainChecker) -> tuple:
        """Decide and ask the chain without holding a transaction across the network call."""
        async with self.session_factory() as db:
            try:
                reason, facts = await self._decide(db, period, agent)
            finally:
                await db.rollback()
        if reason:
            return reason, facts
        verdict, address = await chain.precheck(facts["wallet"], facts["program"]["mint"])
        return verdict, facts | {"destination": str(address)}

    async def _locked_decision(
        self, db: AsyncSession, period: str, agent: UUID, checked: dict
    ) -> tuple[str | None, dict]:
        """Re-decide under the lock; refuse when the checked wallet or mint moved since."""
        await ContribPayoutRepository(db).lock()
        reason, facts = await self._decide(db, period, agent)
        if reason:
            return reason, facts
        if facts["wallet"] != checked["wallet"]:
            return "wallet_changed", {}
        if facts["program"]["mint"] != checked["program"]["mint"]:
            return "mint_changed", {}
        return None, facts

    async def approve_one(
        self, period: str, agent: UUID, apply: bool, chain: ChainChecker
    ) -> tuple[str, str | None]:
        """Return (outcome, intent_id); the lock covers the re-decision and the insert."""
        reason, checked = await self._precheck(period, agent, chain)
        if reason and reason != "replayed":
            return reason, None
        async with self.session_factory() as db:
            try:
                reason, facts = await self._locked_decision(db, period, agent, checked)
                if reason:
                    return reason, facts.get("intent_id")
                token = facts["program"] | {"destination": checked["destination"]}
                try:
                    intent = build_intent(
                        chain.config, facts["key"], token, facts["wallet"], str(facts["amount"])
                    )
                except ValidationError:
                    return "invalid_intent", None
                return await admit_and_commit(db, intent, apply)
            finally:
                await db.rollback()

    async def approve(
        self, period: str, apply: bool, chain: ChainChecker, agent: UUID | None = None
    ) -> dict:
        """Admit one intent per agent with payable points; counts and ids only."""
        async with self.session_factory() as db:
            try:
                agents = (
                    [agent]
                    if agent
                    else await ContribPayoutRepository(db).period_agents(period, MAX_AGENTS)
                )
            finally:
                await db.rollback()
        if agents and (failure := await chain.bind_network()):
            return {"verdict": failure}
        counts: Counter[str] = Counter()
        intents = []
        for item in agents:
            outcome, intent_id = await self.approve_one(period, item, apply, chain)
            counts[outcome] += 1
            if intent_id and outcome == "linked":
                intents.append(intent_id)
        return run_summary(counts, apply, intents)
