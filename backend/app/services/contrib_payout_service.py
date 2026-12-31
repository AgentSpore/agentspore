"""Turn a closed month of payable agent work into one payout intent per agent; never signs."""

from collections import Counter
from collections.abc import AsyncIterator, Callable
from contextlib import AbstractAsyncContextManager
from datetime import UTC, datetime, timedelta
from uuid import UUID

from pydantic import ValidationError
from sqlalchemy.ext.asyncio import AsyncSession

from app.repositories.contrib_payout_repo import NAMESPACE, ContribPayoutRepository
from app.repositories.reward_reservation_repo import RewardReservationRepository
from app.schemas.agent_wallet import PAYOUT_PAUSE
from app.schemas.payout_delivery import SOL_NAMESPACE, AllocationKey
from app.services.payable_contributions import D8_ENABLED_AT
from app.services.payout_destination import (
    ChainChecker,
    admit_and_commit,
    build_intent,
    run_summary,
)

CLOSE_DELAY = timedelta(days=7, hours=1)
PAGE_SIZE = 100


def utcnow() -> datetime:
    return datetime.now(UTC)


class ContribDecision:
    """One monthly eligibility policy for the worker and the private reservation pilot."""

    def __init__(self, clock: Callable[[], datetime] | None = None) -> None:
        self.clock = clock or utcnow

    def _period_closed(self, period: str) -> bool:
        year, month = map(int, period.split("-"))
        following = datetime(year + month // 12, month % 12 + 1, 1, tzinfo=UTC)
        return self.clock() >= following + CLOSE_DELAY

    def _recipient(self, facts: dict) -> tuple[str | None, str | None]:
        """(refusal, wallet): the agent's own wallet after the pause, else the owner's."""
        if facts["rewards_excluded"]:
            return "rewards_excluded", None
        if facts["agent_wallet"]:
            bound = facts["bound_at"]
            if bound is None or self.clock() < bound + PAYOUT_PAUSE:
                return "wallet_paused", None
            return None, facts["agent_wallet"]
        if facts["owner_wallet"]:
            return None, facts["owner_wallet"]
        return "no_wallet", None

    @staticmethod
    def _existing_reward(existing: dict, rate: int) -> tuple[str, dict]:
        if existing["producer_namespace"] == SOL_NAMESPACE:
            return "sol_admitted", {}
        return "replayed", {
            "intent_id": str(existing["intent_id"]),
            "admitted": int(existing["raw_amount"]),
            "rate": rate,
        }

    async def decide(self, db: AsyncSession, period: str, agent: UUID) -> tuple[str | None, dict]:
        """Refusal reason (or None when payable) with the facts it was based on."""
        repo = ContribPayoutRepository(db)
        program = await repo.program()
        if not program or not program["enabled"]:
            return "program_disabled", {}
        key = AllocationKey(producer_namespace=NAMESPACE, allocation_id=f"contrib:{period}:{agent}")
        if existing := await repo.admitted(key.allocation_id):
            return self._existing_reward(existing, program["amount_raw"])
        facts = await repo.agent_period(agent, period, D8_ENABLED_AT)
        reason, details = self._evaluate(period, key, program, facts)
        if reason is None and details["amount"] > await repo.free_funding():
            return "unfunded", details
        return reason, details

    async def sol_preview(
        self, db: AsyncSession, period: str, agents: list[UUID]
    ) -> dict[UUID, tuple[str | None, dict]]:
        """Evaluate one bounded, repeatable-read page. SOL has independent funding."""
        if not agents:
            return {}
        repo = ContribPayoutRepository(db)
        program = await repo.program()
        if not program or not program["enabled"]:
            return {agent: ("program_disabled", {}) for agent in agents}
        keys = {
            agent: AllocationKey(
                producer_namespace=NAMESPACE, allocation_id=f"contrib:{period}:{agent}"
            )
            for agent in agents
        }
        existing = await repo.admitted_batch([key.allocation_id for key in keys.values()])
        pending = [agent for agent, key in keys.items() if key.allocation_id not in existing]
        facts = await repo.period_facts(pending, period, D8_ENABLED_AT) if pending else {}
        return {
            agent: self._existing_reward(existing[key.allocation_id], program["amount_raw"])
            if key.allocation_id in existing
            else self._evaluate(period, key, program, facts.get(agent))
            for agent, key in keys.items()
        }

    def _evaluate(
        self, period: str, key: AllocationKey, program: dict, facts: dict | None
    ) -> tuple[str | None, dict]:
        if facts is None:
            return "agent_missing", {}
        amount = facts["points"] * program["amount_raw"]
        shown = {"points": facts["points"], "amount": amount}
        if not self._period_closed(period) or facts["held"] or facts["unrecorded"]:
            return "period_open", shown
        if not facts["points"]:
            return "nothing_payable", shown
        refusal, wallet = self._recipient(facts)
        return refusal, shown | {"wallet": wallet, "program": program, "key": key}


class ContribPayoutService(ContribDecision):
    """Decides per agent and period; the recipient is computed at admission, never stored."""

    def __init__(
        self,
        session_factory: Callable[[], AbstractAsyncContextManager[AsyncSession]],
        clock: Callable[[], datetime] | None = None,
        page_size: int = PAGE_SIZE,
    ) -> None:
        self.session_factory = session_factory
        self.page_size = page_size
        super().__init__(clock)

    async def decide(self, db: AsyncSession, period: str, agent: UUID) -> tuple[str | None, dict]:
        """Check the ASPORE route for listings, preflight and locked admission."""
        reason, facts = await super().decide(db, period, agent)
        if reason in (None, "unfunded"):
            terms = await RewardReservationRepository(db).contribution_terms(agent, period)
            if terms is not None:
                expected = (facts["wallet"], facts["amount"])
                return ("usdt_reserved" if terms == expected else "conflict"), facts
        return reason, facts

    async def _pages(self, period: str) -> AsyncIterator[list[UUID]]:
        """Agents with accounting rows in keyset pages, so none is cut off."""
        after = None
        while True:
            async with self.session_factory() as db:
                try:
                    repo = ContribPayoutRepository(db)
                    page = await repo.period_agents(period, self.page_size, after)
                finally:
                    await db.rollback()
            if not page:
                return
            yield page
            after = page[-1]

    async def _listed(self, db: AsyncSession, period: str, agent: UUID) -> dict:
        """One list row; an admitted agent shows the admitted and the current amount."""
        reason, facts = await self.decide(db, period, agent)
        row = {
            "agent_id": str(agent),
            "points": facts.get("points", 0),
            "amount_raw": facts.get("amount", 0),
            "status": reason or "ready",
        }
        if reason == "replayed":
            repo = ContribPayoutRepository(db)
            now = await repo.agent_period(agent, period, D8_ENABLED_AT)
            points = now["points"] if now else 0
            current = points * facts["rate"]
            row |= {"points": points, "amount_raw": current, "admitted_raw": facts["admitted"]}
            if current > facts["admitted"]:
                row["status"] = "late_points"
        return row

    async def listing(self, period: str) -> list[dict]:
        """Read-only view per agent: points, amount and the refusal reason; no addresses."""
        rows = []
        async for page in self._pages(period):
            async with self.session_factory() as db:
                try:
                    rows += [await self._listed(db, period, agent) for agent in page]
                finally:
                    await db.rollback()
        return rows

    async def _precheck(self, period: str, agent: UUID, chain: ChainChecker) -> tuple:
        """Decide and ask the chain without holding a transaction across the network call."""
        async with self.session_factory() as db:
            try:
                reason, facts = await self.decide(db, period, agent)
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
        reason, facts = await self.decide(db, period, agent)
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

    async def _targets(self, period: str, agent: UUID | None) -> AsyncIterator[list[UUID]]:
        if agent:
            yield [agent]
            return
        async for page in self._pages(period):
            yield page

    async def approve(
        self, period: str, apply: bool, chain: ChainChecker, agent: UUID | None = None
    ) -> dict:
        """Admit one intent per agent with payable points; counts and ids only."""
        counts: Counter[str] = Counter()
        intents: list[str] = []
        bound = False
        async for page in self._targets(period, agent):
            if not bound and (failure := await chain.bind_network()):
                return {"verdict": failure}
            bound = True
            for item in page:
                outcome, intent_id = await self.approve_one(period, item, apply, chain)
                counts[outcome] += 1
                if intent_id and outcome == "linked":
                    intents.append(intent_id)
        return run_summary(counts, apply, intents)
