"""A monthly preview never reserves funds, signs, or dispatches a transaction."""

import asyncio
from collections import Counter
from collections.abc import Callable
from datetime import datetime

import httpx
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.repositories.contrib_payout_repo import ContribPayoutRepository
from app.repositories.sol_budget_repo import SolBudgetRepository
from app.schemas.payout_delivery import (
    SOL_MAINNET,
    SOL_NAMESPACE,
    SOL_NATIVE_MINT,
    SYSTEM_PROGRAM,
    AllocationIntent,
)
from app.schemas.sol_budget import SolBudget
from app.services.contrib_payout_service import ContribDecision, utcnow
from app.services.payout_delivery_service import rpc_call
from app.services.payout_destination import plain_system_account

PEERS = ("https://api.mainnet-beta.solana.com", "https://solana-mainnet.gateway.tatum.io")
FALLBACK = "https://solana-rpc.publicnode.com"
FINAL = {"commitment": "finalized"}
MAX_AGENTS = 1000


class SolBacking:
    """Compare direct reads from two fixed providers at or above a shared slot floor."""

    def __init__(self, transport: httpx.MockTransport | None) -> None:
        self.transport = transport

    @staticmethod
    def _number(value: object) -> int:
        if type(value) is not int or not 0 <= value < 2**64:
            raise ValueError
        return value

    def _head(self, client: httpx.Client, peer: str) -> int:
        if rpc_call(client, peer, "getGenesisHash", []) != SOL_MAINNET:
            raise ValueError
        return self._number(rpc_call(client, peer, "getSlot", [FINAL]))

    def _read(self, client: httpx.Client, peer: str, treasury: str, floor: int) -> tuple[int, int]:
        result = rpc_call(
            client,
            peer,
            "getAccountInfo",
            [treasury, {**FINAL, "minContextSlot": floor, "encoding": "base64"}],
        )
        slot = self._number(result["context"]["slot"])
        rent = self._number(rpc_call(client, peer, "getMinimumBalanceForRentExemption", [0, FINAL]))
        if not rent or not floor <= slot <= floor + 32:
            raise ValueError
        account = result["value"]
        if (
            not plain_system_account(account)
            or account is None
            or account["executable"] is not False
            or account["data"] != ["", "base64"]
        ):
            raise ValueError
        return self._number(account["lamports"]), rent

    def verify(self, treasury: str, last_slot: int) -> tuple[int, int]:
        with httpx.Client(timeout=5, transport=self.transport, trust_env=False) as client:
            try:
                return self._pair(client, PEERS, treasury, last_slot)
            except httpx.HTTPStatusError as exc:
                if exc.response.status_code != 429 or exc.request.url != httpx.URL(PEERS[1]):
                    raise
                # Restart both reads. Never replace a disagreeing observation.
                return self._pair(client, (PEERS[0], FALLBACK), treasury, last_slot)

    def _pair(
        self, client: httpx.Client, peers: tuple[str, str], treasury: str, last_slot: int
    ) -> tuple[int, int]:
        heads = [self._head(client, peer) for peer in peers]
        floor = max(heads)
        if not min(heads) or floor - min(heads) > 32 or floor < last_slot:
            raise ValueError
        observations = [self._read(client, peer, treasury, floor) for peer in peers]
        if observations[0] != observations[1]:
            raise ValueError
        return observations[0]


class SolBudgetService:
    def __init__(
        self,
        maker: async_sessionmaker[AsyncSession],
        transport: httpx.MockTransport | None = None,
        clock: Callable[[], datetime] = utcnow,
    ) -> None:
        self.maker = maker
        self.clock = clock
        self.backing = SolBacking(transport)

    @staticmethod
    def _reward(policy: SolBudget, agent: str, facts: dict) -> int:
        amount = facts["points"] * policy.rate
        AllocationIntent(
            producer_namespace=SOL_NAMESPACE,
            allocation_id=f"contrib:{policy.period}:{agent}",
            genesis_hash=SOL_MAINNET,
            program=SYSTEM_PROGRAM,
            mint=SOL_NATIVE_MINT,
            source=policy.treasury,
            authority=policy.treasury,
            fee_payer=policy.treasury,
            recipient=facts["wallet"],
            destination=facts["wallet"],
            decimals=9,
            raw_amount=str(amount),
        )
        return amount

    async def _snapshot(self, policy: SolBudget) -> dict:
        now = self.clock()
        decision = ContribDecision(clock=lambda: now)
        rewards = {}
        skipped = Counter()
        async with self.maker.begin() as db:
            totals = await SolBudgetRepository(db).snapshot(policy)
            if totals["foreign_pending"]:
                return {"status": "treasury_mismatch"}
            agents = await ContribPayoutRepository(db).period_agents(
                policy.period, MAX_AGENTS + 1, None
            )
            if len(agents) > MAX_AGENTS:
                return {"status": "too_many_agents"}
            reserved = await SolBudgetRepository(db).reserved(policy.period)
            candidates = [
                agent for agent in agents if f"contrib:{policy.period}:{agent}" not in reserved
            ]
            if len(candidates) < len(agents):
                skipped["usdt_reserved"] = len(agents) - len(candidates)
            decisions = await decision.sol_preview(db, policy.period, candidates)
            for agent, (reason, facts) in decisions.items():
                if reason is not None:
                    skipped[reason] += 1
                    continue
                rewards[str(agent)] = self._reward(policy, str(agent), facts)
        return {**totals, "rewards": rewards, "skipped": dict(skipped)}

    async def preview(self, **terms) -> dict:
        policy = SolBudget(**terms)
        plan = await self._snapshot(policy)
        if "status" in plan:
            return plan
        amounts = plan["rewards"].values()
        new = sum(amounts) + policy.fee * len(amounts)
        plan["monthly"] = plan["spent"] + policy.fee * plan["transfers"] + new
        if max(amounts, default=0) > policy.transfer_limit:
            return plan | {"status": "transfer_limit"}
        if plan["monthly"] > policy.monthly_limit:
            return plan | {"status": "monthly_limit"}
        if not amounts and not plan["pending"]:
            return plan | {"status": "empty"}
        try:
            balance, rent = await asyncio.to_thread(
                self.backing.verify, policy.treasury, plan["last_slot"]
            )
        except (ValueError, TypeError, KeyError, httpx.HTTPError):
            return plan | {"status": "unverified"}
        required = (
            new + plan["pending"] + policy.fee * plan["unresolved"] + max(policy.reserve, rent)
        )
        return plan | {
            "required": required,
            "balance": balance,
            "status": "covered" if balance >= required else "shortfall",
        }
