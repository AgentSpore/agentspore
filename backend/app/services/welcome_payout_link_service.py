"""Bind available welcome grants to payout intents; never signs or sends."""

from collections import Counter
from typing import Literal
from uuid import UUID

import httpx
from pydantic import ValidationError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.repositories.welcome_agent_reward_repo import NAMESPACE as AGENT_NAMESPACE
from app.repositories.welcome_agent_reward_repo import WelcomeAgentRewardRepository
from app.repositories.welcome_payout_link_repo import NAMESPACE, WelcomePayoutLinkRepository
from app.repositories.welcome_reward_repo import WelcomeRewardRepository
from app.schemas.payout_delivery import AllocationKey, NetworkConfig
from app.services.payout_destination import (
    ChainChecker,
    admit_and_commit,
    build_intent,
    run_summary,
)
from app.services.welcome_agent_reward_service import WelcomeAgentRewardService
from app.services.welcome_reward_service import WelcomeRewardService

MAX_ITEMS = 500
Path = Literal["user", "agent"]
PATHS: tuple[Path, ...] = ("user", "agent")
SUBJECT_KEY = {"user": "owner_user_id", "agent": "agent_id"}


class WelcomePayoutLinkService:
    """Holds the trusted network binding and a reusable RPC client."""

    def __init__(
        self,
        session_factory: async_sessionmaker[AsyncSession],
        config: NetworkConfig,
        client: httpx.Client,
    ):
        self.session_factory = session_factory
        self.config = config
        self.client = client

    @property
    def chain(self) -> ChainChecker:
        """Built per use: the network binding follows `config` and `client` as they are now."""
        return ChainChecker(self.config, self.client)

    async def candidates(
        self, limit: int, after: tuple | None = None, path: Path = "user"
    ) -> list[dict]:
        async with self.session_factory() as db:
            try:
                if path == "agent":
                    return await WelcomeAgentRewardRepository(db).link_candidates(limit, after)
                return await WelcomePayoutLinkRepository(db).candidates(limit, after)
            finally:
                await db.rollback()

    @staticmethod
    async def _refusal(db: AsyncSession, subject: UUID, path: Path) -> str | None:
        """Advance reservation until available; None when it is, else the skip reason.

        The subject row stays locked in this transaction.
        """
        if path == "agent":
            agents = WelcomeAgentRewardRepository(db)
            service = WelcomeAgentRewardService(agents, WelcomeRewardRepository(db))
            return await service.link_refusal(subject)
        service = WelcomeRewardService(WelcomeRewardRepository(db))
        view = await service.advance(subject)
        if view.state == "frozen" and view.reason == "reserved":
            view = await service.advance(subject)
        return None if view.state == "available" and view.reason == "available" else "not_available"

    @staticmethod
    async def _facts(db: AsyncSession, subject: UUID, path: Path) -> dict | None:
        if path == "agent":
            return await WelcomeAgentRewardRepository(db).payout_facts(subject)
        return await WelcomePayoutLinkRepository(db).payout_facts(subject)

    @staticmethod
    async def _wallet_taken(db: AsyncSession, facts: dict, path: Path) -> bool:
        """Another welcome payout or open grant already holds this wallet (program lock held)."""
        if path == "agent":
            return await WelcomeAgentRewardRepository(db).wallet_taken(
                facts["wallet"], facts["grant_id"]
            )
        taken = await WelcomeRewardRepository(db).welcome_intent_wallets(
            [facts["wallet"]], facts["grant_id"]
        )
        return bool(taken)

    async def _precheck(self, subject: UUID, path: Path, apply: bool) -> tuple[str | None, dict]:
        """Decide without holding a transaction across the network call.

        An agent grant frozen on the way is kept when `apply`, so its funds stay reserved while
        the wallet pause runs.
        """
        async with self.session_factory() as db:
            try:
                if reason := await self._refusal(db, subject, path):
                    if apply and path == "agent":
                        await db.commit()
                    return reason, {}
                facts = await self._facts(db, subject, path) or {}
            finally:
                await db.rollback()
        if not facts.get("wallet"):
            return "no_wallet", facts
        verdict, address = await self.chain.precheck(facts["wallet"], facts["mint"])
        if verdict:
            return verdict, facts
        return None, facts | {"destination": str(address)}

    async def _locked_refusal(
        self, db: AsyncSession, subject: UUID, checked: dict, path: Path
    ) -> tuple[str | None, dict]:
        """Re-read under the lock and refuse a row whose checked facts moved since the precheck."""
        if reason := await self._refusal(db, subject, path):
            return reason, {}
        facts = await self._facts(db, subject, path)
        if not facts or facts["wallet"] != checked["wallet"]:
            return "wallet_changed", {}
        if facts["mint"] != checked["mint"]:
            return "mint_changed", {}
        if await self._wallet_taken(db, facts, path):
            return "wallet_already_rewarded", {}
        return None, facts

    async def link_one(
        self, subject: UUID, apply: bool, path: Path = "user"
    ) -> tuple[str, str | None]:
        """Return (outcome, intent_id); one transaction covers advance and admission."""
        reason, checked = await self._precheck(subject, path, apply)
        if reason:
            return reason, None
        async with self.session_factory() as db:
            try:
                reason, facts = await self._locked_refusal(db, subject, checked, path)
                if reason:
                    return reason, None
                namespace = AGENT_NAMESPACE if path == "agent" else NAMESPACE
                key = AllocationKey(
                    producer_namespace=namespace, allocation_id=str(facts["grant_id"])
                )
                try:
                    intent = build_intent(
                        self.config,
                        key,
                        facts | {"destination": checked["destination"]},
                        facts["wallet"],
                        str(facts["amount_raw"]),
                    )
                except ValidationError:
                    return "invalid_intent", None
                return await admit_and_commit(db, intent, apply)
            finally:
                await db.rollback()

    async def _link_path(
        self, path: Path, page_size: int, apply: bool, cap: int, bound: bool
    ) -> tuple[Counter[str], list[str], bool] | str:
        """Walk one path's candidates by keyset pages; a string is a network-binding failure."""
        counts: Counter[str] = Counter()
        intents: list[str] = []
        cursor, seen = None, 0
        while seen < cap:
            page = await self.candidates(min(page_size, cap - seen), cursor, path)
            if not page:
                break
            if not bound and (failure := await self.chain.bind_network()):
                return failure
            bound = True
            for candidate in page:
                outcome, intent_id = await self.link_one(candidate[SUBJECT_KEY[path]], apply, path)
                counts[outcome] += 1
                if intent_id and outcome == "linked":
                    intents.append(intent_id)
            seen += len(page)
            cursor = (page[-1]["created_at"], page[-1]["grant_id"])
        return counts, intents, bound

    async def link(self, page_size: int, apply: bool, cap: int = MAX_ITEMS) -> dict:
        """Link user grants, then agent grants; keyset pages keep skipped grants from starving."""
        counts: Counter[str] = Counter()
        intents: list[str] = []
        bound = False
        for path in PATHS:
            result = await self._link_path(path, page_size, apply, cap, bound)
            if isinstance(result, str):
                return {"verdict": result}
            counts += result[0]
            intents += result[1]
            bound = result[2]
        return run_summary(counts, apply, intents)
