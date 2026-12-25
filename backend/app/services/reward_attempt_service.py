"""Open and revoke payout attempts of the private USDT pilot."""

import asyncio
import hashlib
from uuid import UUID

import httpx
from loguru import logger
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.repositories.contrib_payout_repo import ContribPayoutRepository
from app.repositories.reward_reservation_repo import RewardReservationRepository
from app.repositories.reward_settlement_repo import RewardSettlementRepository
from app.schemas.payout_delivery import CompileRequest, NetworkConfig, SigningRequest
from app.services.payout_delivery_service import RECEIPT_ERRORS, NetworkMismatchError
from app.services.payout_network_config import fetch_live_blockhash
from app.services.reward_review_service import compile_review
from app.services.reward_status_service import LEDGER_ERRORS


def request_digest(request: SigningRequest) -> str:
    """Bind an attempt to every field of the request, the attempt number included."""
    return hashlib.sha256(request.model_dump_json().encode()).hexdigest()


def ledger_stopped(exc: Exception) -> str:
    # The error text carries SQL parameters. Log its kind only.
    state = getattr(getattr(exc, "orig", exc), "sqlstate", None)
    logger.error("USDT ledger step stopped: {} {}", type(exc).__name__, state)
    return "ledger_unavailable"


async def lock_outcomes(db: AsyncSession) -> None:
    """Serialise attempt writes: the payout lock first, then the pool row."""
    await ContribPayoutRepository(db).lock_briefly()
    await RewardReservationRepository(db).lock_pool()


class RewardAttemptService:
    """One open attempt per reward. No session stays open during a network call."""

    review_seconds = 5

    def __init__(
        self,
        sessions: async_sessionmaker[AsyncSession],
        client: httpx.Client,
        config: NetworkConfig,
    ) -> None:
        self.sessions = sessions
        self.client = client
        self.config = config

    async def prepare(
        self, quote: UUID, worker: UUID, expected: int
    ) -> tuple[SigningRequest, int] | str:
        """Return a request on a fresh blockhash with its deadline, or the refusal."""
        try:
            latest = await self._latest(quote)
            if latest and latest["kind"] in (None, "settled"):
                return "attempt_open" if latest["kind"] is None else "already_dispatched"
            draft = await self._draft(quote, worker, latest["epoch"] + 1 if latest else 1, expected)
            if isinstance(draft, str):
                return draft
            async with self.sessions() as db, db.begin():
                await lock_outcomes(db)
                # INVARIANT(usdt-pilot): the request leaves only after its attempt is durable.
                ends = await RewardSettlementRepository(db).record(
                    (quote, draft.epoch),
                    request_digest(draft),
                    int(draft.last_valid_block_height),
                )
        except LEDGER_ERRORS as exc:
            return ledger_stopped(exc)
        return "attempt_open" if ends is None else (draft, ends)

    async def revoke(self, quote: UUID, epoch: int, digest: str) -> str:
        """Forbid the dispatch of an attempt for good, unless it has been claimed."""
        try:
            async with self.sessions() as db, db.begin():
                await lock_outcomes(db)
                repo = RewardSettlementRepository(db)
                latest = await repo.latest(quote)
                if latest is None or latest["epoch"] != epoch:
                    return "absent"
                if latest["request_digest"] != digest:
                    return "request_mismatch"
                if latest["authorized"]:
                    return "already_dispatched"
                await repo.revoke(quote, epoch)
        except LEDGER_ERRORS as exc:
            return ledger_stopped(exc)
        return "revoked"

    async def _latest(self, quote: UUID) -> dict | None:
        async with self.sessions() as db:
            return await RewardSettlementRepository(db).latest(quote)

    async def _draft(
        self, quote: UUID, worker: UUID, epoch: int, expected: int
    ) -> SigningRequest | str:
        try:
            blockhash, height = await asyncio.to_thread(
                fetch_live_blockhash, self.client, self.config
            )
            context = CompileRequest(
                intent_id=quote,
                worker_id=worker,
                epoch=epoch,
                genesis_hash=self.config.trusted_genesis_hash,
                recent_blockhash=blockhash,
                last_valid_block_height=height,
            )
        except NetworkMismatchError:
            return "wrong_network"
        except RECEIPT_ERRORS:
            return "rpc_unverified"
        try:
            async with asyncio.timeout(self.review_seconds):
                return await compile_review(
                    self.sessions, self.client, self.config, context, expected
                )
        except TimeoutError:
            return "review_timeout"
