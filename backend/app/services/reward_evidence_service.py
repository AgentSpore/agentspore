"""Collect the documents the offline signer checks, from the ledger and the chain only."""

import asyncio
import time
from uuid import UUID

import httpx
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.repositories.reward_reservation_repo import RewardReservationRepository
from app.repositories.reward_settlement_repo import RewardSettlementRepository
from app.schemas.payout_delivery import NetworkConfig, SigningRequest
from app.services.payout_delivery_service import RECEIPT_ERRORS, rpc_call
from app.services.reward_accounting import audit
from app.services.reward_attempt_service import ledger_stopped, lock_outcomes
from app.services.reward_review_service import SEND_MARGIN_BLOCKS
from app.services.reward_settlement_service import RewardSettlementService
from app.services.reward_status_service import LEDGER_ERRORS
from app.services.reward_treasury import TreasuryBalance, read_treasury


class RewardEvidenceService:
    def __init__(
        self,
        sessions: async_sessionmaker[AsyncSession],
        client: httpx.Client,
        config: NetworkConfig,
    ) -> None:
        self.sessions = sessions
        self.client = client
        self.config = config

    @staticmethod
    async def terms(sessions: async_sessionmaker[AsyncSession], quote: UUID) -> dict | str:
        """The reward a person approves: quote, wallet and amount."""
        async with sessions() as db:
            found = await RewardReservationRepository(db).signed_reservation(quote)
        if found is None:
            return "not_reserved"
        offer = found[0]
        return {"quote_id": str(quote), "wallet": offer.wallet, "usdt_raw": offer.usdt_raw}

    def binding(self, request: SigningRequest) -> dict:
        """The attempt a request belongs to, as the signer compares it."""
        fields = {"intent_id", "worker_id", "epoch", "recent_blockhash", "last_valid_block_height"}
        return request.model_dump(mode="json", include=fields) | {
            "quote_id": str(request.intent_id),
            "payer": self.config.signer_pubkey,
            "asset": "usdt-solana",
            "creates_ata": False,
        }

    async def collect(self, request: SigningRequest, digest: str, expected: int) -> dict | str:
        """Return the evidence for an open attempt, or why there is none.

        `digest` covers the request file as the signer reads it.
        """
        try:
            async with self.sessions() as db:
                latest = await RewardSettlementRepository(db).latest(request.intent_id)
            if isinstance(refused := self._open(latest, request, digest), str):
                return refused
            # Taken before the first network read, so the age is never understated.
            checked_at = int(time.time())
            observed = await self._observe(request)
            if isinstance(observed, str):
                return observed
            proof = await self._matched(request, digest, expected, observed[1])
        except LEDGER_ERRORS as exc:
            return ledger_stopped(exc)
        if isinstance(proof, str):
            return proof
        return proof | {"checked_at": checked_at, "height": observed[0]}

    async def _observe(self, request: SigningRequest) -> tuple[int, TreasuryBalance] | str:
        try:
            balance = await asyncio.to_thread(read_treasury, self.client, self.config)
            height = await asyncio.to_thread(self._height, balance.slot)
        except RECEIPT_ERRORS:
            return "rpc_unverified"
        if height >= int(request.last_valid_block_height) - SEND_MARGIN_BLOCKS:
            return "expired"
        return height, balance

    def _height(self, slot: int) -> int:
        """The finalized height from a node that has reached the slot of the balance."""
        options = {"commitment": "finalized", "minContextSlot": slot}
        endpoint = str(self.config.rpc_endpoint)
        height = rpc_call(self.client, endpoint, "getBlockHeight", [options])
        if type(height) is not int or height <= 0:
            raise ValueError
        return height

    async def _matched(
        self, request: SigningRequest, digest: str, expected: int, balance: TreasuryBalance
    ) -> dict | str:
        """Read the attempt and the totals under the locks every outcome takes."""
        quote = request.intent_id
        async with self.sessions() as db, db.begin():
            await lock_outcomes(db)
            repo = RewardSettlementRepository(db)
            latest = self._open(await repo.latest(quote), request, digest)
            if isinstance(latest, str):
                return latest
            prior = await repo.outcome_before(quote, request.epoch)
            # INVARIANT(usdt-pilot): a new attempt is signed only after a closed, unpaid one.
            if prior not in ((None,) if request.epoch == 1 else ("failed", "expired")):
                return "prior_unresolved"
            verdict = await audit(db, expected, balance)
            if verdict != "matched":
                return verdict
            routes = RewardReservationRepository(db)
            available, reserved, paid = await routes.funding_snapshot()
        terms = await self.terms(self.sessions, quote)
        if isinstance(terms, str):
            return terms
        same = ("intent_id", "worker_id", "epoch")
        return terms | {
            **request.model_dump(mode="json", include=set(same)),
            "payer": self.config.signer_pubkey,
            "status": "review",
            "result": verdict,
            "request_sha256": digest,
            "lease_expires_at": int(latest["expires_at"]),
            "prior_outcome": prior,
            "paid_raw": str(paid),
            "reserved_raw": str(reserved),
            "available_raw": str(available),
            "expected_usdt_raw": str(expected),
            "treasury_usdt_raw": str(balance.units),
        }

    @staticmethod
    def _open(latest: dict | None, request: SigningRequest, digest: str) -> dict | str:
        """The attempt while it may still be sent, or why it may not."""
        if latest is None:
            return "no_attempt"
        if refusal := RewardSettlementService._attempt_refusal(latest, request):
            return refusal
        return latest if latest["request_digest"] == digest else "request_mismatch"
