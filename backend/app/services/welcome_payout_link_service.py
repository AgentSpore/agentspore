"""Bind available welcome grants to payout intents; never signs or sends."""

from collections import Counter
from uuid import UUID

import httpx
from pydantic import ValidationError
from solders.pubkey import Pubkey
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.repositories.payout_delivery_repo import PayoutDeliveryRepository
from app.repositories.welcome_payout_link_repo import NAMESPACE, WelcomePayoutLinkRepository
from app.repositories.welcome_reward_repo import WelcomeRewardRepository
from app.schemas.payout_delivery import AllocationKey, NetworkConfig
from app.services.payout_delivery_service import admit_intent
from app.services.payout_destination import ChainChecker, associated_token_account, build_intent
from app.services.welcome_reward_service import WelcomeRewardService

OUTCOMES = {"accepted": "linked", "replayed": "replayed", "conflict": "conflict"}
MAX_ITEMS = 500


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

    async def candidates(self, limit: int, after: tuple | None = None) -> list[dict]:
        async with self.session_factory() as db:
            try:
                return await WelcomePayoutLinkRepository(db).candidates(limit, after)
            finally:
                await db.rollback()

    @staticmethod
    async def _available(db: AsyncSession, owner: UUID) -> bool:
        """Advance reservation until available; the owner row stays locked in this transaction."""
        service = WelcomeRewardService(WelcomeRewardRepository(db))
        view = await service.advance(owner)
        if view.state == "frozen" and view.reason == "reserved":
            view = await service.advance(owner)
        return view.state == "available" and view.reason == "available"

    async def _precheck(self, owner: UUID) -> tuple[str | None, dict]:
        """Decide without holding a transaction across the network call."""
        async with self.session_factory() as db:
            try:
                if not await self._available(db, owner):
                    return "not_available", {}
                facts = await WelcomePayoutLinkRepository(db).payout_facts(owner) or {}
            finally:
                await db.rollback()
        if not facts.get("wallet"):
            return "no_wallet", facts
        try:
            address = associated_token_account(
                Pubkey.from_string(facts["wallet"]), Pubkey.from_string(facts["mint"])
            )
        except ValueError:
            return "invalid_wallet", facts
        if verdict := await self.chain.verdict(facts["wallet"], facts["mint"], address):
            return verdict, facts
        return None, facts | {"destination": str(address)}

    async def link_one(self, owner: UUID, apply: bool) -> tuple[str, str | None]:
        """Return (outcome, intent_id); one transaction covers advance and admission."""
        reason, checked = await self._precheck(owner)
        if reason:
            return reason, None
        async with self.session_factory() as db:
            try:
                if not await self._available(db, owner):
                    return "not_available", None
                facts = await WelcomePayoutLinkRepository(db).payout_facts(owner)
                if not facts or facts["wallet"] != checked["wallet"]:
                    return "wallet_changed", None
                if await WelcomeRewardRepository(db).welcome_intent_wallets(
                    [facts["wallet"]], facts["grant_id"]
                ):
                    return "wallet_already_rewarded", None
                key = AllocationKey(
                    producer_namespace=NAMESPACE, allocation_id=str(facts["grant_id"])
                )
                try:
                    intent = build_intent(
                        self.config, key, facts, facts["wallet"], str(facts["amount_raw"])
                    )
                except ValidationError:
                    return "invalid_intent", None
                result = await admit_intent(PayoutDeliveryRepository(db), intent)
                outcome = OUTCOMES.get(result["verdict"])
                if outcome is None:
                    raise RuntimeError("admission failed")
                if apply and outcome != "conflict":
                    await db.commit()
                return outcome, result.get("intent_id") if apply else None
            finally:
                await db.rollback()

    async def link(self, page_size: int, apply: bool, cap: int = MAX_ITEMS) -> dict:
        """Walk candidates by keyset pages, so skipped grants never starve later ones."""
        counts: Counter[str] = Counter()
        intents: list[str] = []
        cursor, seen, bound = None, 0, False
        while seen < cap:
            page = await self.candidates(min(page_size, cap - seen), cursor)
            if not page:
                break
            if not bound and (failure := await self.chain.bind_network()):
                return {"verdict": failure}
            bound = True
            for candidate in page:
                outcome, intent_id = await self.link_one(candidate["owner_user_id"], apply)
                counts[outcome] += 1
                if intent_id and outcome == "linked":
                    intents.append(intent_id)
            seen += len(page)
            cursor = (page[-1]["created_at"], page[-1]["grant_id"])
        totals = {name: counts.pop(name, 0) for name in ("linked", "replayed", "conflict")}
        return {
            "verdict": "ok",
            "applied": apply,
            **totals,
            "skipped": dict(counts),
            "intents": intents,
        }
