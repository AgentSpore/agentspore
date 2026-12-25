"""Private USDT pilot: send and reconcile attempts. No public or automatic entry point."""

import asyncio
import base64
import time
from uuid import UUID

import httpx
from solders.message import Message
from solders.signature import Signature
from spl.token.constants import TOKEN_PROGRAM_ID
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.repositories.reward_reservation_repo import RewardReservationRepository
from app.repositories.reward_settlement_repo import RewardSettlementRepository
from app.schemas.payout_delivery import (
    USDT_MINT,
    CompileRequest,
    NetworkConfig,
    SignedCandidate,
    SignedEnvelope,
    SigningRequest,
    TokenBalance,
)
from app.services.contrib_choice_service import ContribChoiceService
from app.services.payout_delivery_service import RECEIPT_ERRORS, rpc_call
from app.services.payout_transaction import parse_signed_candidate
from app.services.reward_attempt_service import ledger_stopped, lock_outcomes, request_digest
from app.services.reward_review_service import compile_review
from app.services.reward_send_service import RewardSendService
from app.services.reward_status_service import LEDGER_ERRORS
from app.services.reward_treasury import MAINNET


class RewardSettlementService:
    review_seconds = 5
    # From the start of dispatch. SEND_MARGIN_BLOCKS covers this window.
    claim_seconds = 10

    def __init__(
        self,
        sessions: async_sessionmaker[AsyncSession],
        client: httpx.Client,
        config: NetworkConfig,
    ) -> None:
        self.sessions = sessions
        self.client = client
        self.config = config
        self.sender = RewardSendService(client, str(config.rpc_endpoint))

    async def dispatch(
        self, approved: SigningRequest, envelope: SignedEnvelope, expected: int
    ) -> str:
        """Claim an operator-approved attempt once and send its bytes. Any result but
        `submitted` or `pending` means that nothing was sent by this call.
        """
        started = time.time()
        wire = envelope.signed_transaction_base64
        try:
            candidate = parse_signed_candidate(wire)
            context = CompileRequest(
                **envelope.model_dump(exclude={"signed_transaction_base64", "format_version"}),
                recent_blockhash=candidate.recent_blockhash,
            )
        except ValueError:
            return "invalid_envelope"
        signature = str(Signature.from_bytes(candidate.first_signature))
        signed = (signature, candidate.transaction_digest)
        try:
            lease_end = await self._lease_end(approved)
            if isinstance(lease_end, str):
                return lease_end
            deadline = min(lease_end, int(started) + self.claim_seconds)
            refusal = await self._review_refusal(
                approved, candidate, context, expected
            ) or await self._claim(approved, signed, deadline)
        except LEDGER_ERRORS as exc:
            return ledger_stopped(exc)
        last_valid = int(approved.last_valid_block_height)
        return refusal or await self._send(wire, signature, lease_end, last_valid)

    async def _lease_end(self, approved: SigningRequest) -> float | str:
        """The deadline of the attempt, or why it can no longer be sent."""
        async with self.sessions() as db:
            if await RewardReservationRepository(db).dispatched(approved.intent_id):
                return "already_dispatched"
            latest = await RewardSettlementRepository(db).latest(approved.intent_id)
        refusal = self._attempt_refusal(latest, approved)
        return latest["expires_at"] if latest and not refusal else refusal or "no_attempt"

    @staticmethod
    def _attempt_refusal(latest: dict | None, approved: SigningRequest) -> str | None:
        if latest is None:
            return "no_attempt"
        if latest["epoch"] != approved.epoch or latest["request_digest"] != request_digest(
            approved
        ):
            return "request_mismatch"
        # INVARIANT(usdt-pilot): a closed attempt is never sent; its successor may be open.
        if latest["kind"] is not None:
            return "attempt_closed"
        if latest["authorized"] is not None:
            return "already_dispatched" if latest["authorized"] else "lease_revoked"
        return "lease_expired" if latest["lapsed"] else None

    async def _review_refusal(
        self,
        approved: SigningRequest,
        candidate: SignedCandidate,
        context: CompileRequest,
        expected: int,
    ) -> str | None:
        """Rebuild the transfer from the ledger and the chain with no transaction open."""
        try:
            async with asyncio.timeout(self.review_seconds):
                draft = await compile_review(
                    self.sessions, self.client, self.config, context, expected
                )
        except TimeoutError:
            return "review_timeout"
        if isinstance(draft, str):
            return draft
        message = base64.b64encode(candidate.message_bytes).decode()
        if draft != approved or message != approved.unsigned_message_base64:
            return "request_mismatch"
        return None

    async def _claim(
        self, approved: SigningRequest, signed: tuple[str, str], deadline: float
    ) -> str | None:
        """Take the only send right, or name the refusal."""
        # INVARIANT(usdt-pilot): commit before the send, or a crash allows a second payment.
        async with self.sessions() as db, db.begin():
            if refusal := await self._locked_refusal(db, approved):
                return refusal
            claimed = await RewardSettlementRepository(db).claim(
                (approved.intent_id, approved.epoch), signed, self.config, deadline
            )
        return None if claimed else "claim_refused"

    async def _locked_refusal(self, db: AsyncSession, approved: SigningRequest) -> str | None:
        routes = RewardReservationRepository(db)
        reservation = await routes.signed_reservation(approved.intent_id)
        if reservation is None:
            return "not_reserved"
        # INVARIANT(usdt-pilot): this takes the payout lock that revocation and outcomes hold.
        if not await ContribChoiceService(db).lock_eligible(reservation[0]):
            return "ineligible"
        latest = await RewardSettlementRepository(db).latest(approved.intent_id)
        return self._attempt_refusal(latest, approved)

    async def _send(self, wire: str, signature: str, lease_end: float, last_valid: int) -> str:
        # INVARIANT(usdt-pilot): only the committing caller sends, and only these signed bytes,
        # even after a lost reply. The first send must start before the lease ends.
        if time.time() >= lease_end:
            return "pending"
        return await self.sender.deliver(wire, signature, last_valid)

    async def reconcile(self, quote: UUID) -> str:
        """Record `settled` or `failed` for the newest attempt from its finalized receipt."""
        try:
            async with self.sessions() as db:
                repo = RewardSettlementRepository(db)
                latest, row = await repo.latest(quote), await repo.sent(quote)
            if latest is None:
                return "absent"
            if latest["kind"] is not None:
                return latest["kind"]
            # INVARIANT(usdt-pilot): never answer with the outcome of an older attempt. The
            # operator would take signed bytes that can still land for dead ones.
            if latest["signature"] is None or row is None:
                return "not_sent"
            evidence = await self._evidence(row)
            if isinstance(evidence, str):
                return evidence
            async with self.sessions() as db, db.begin():
                await lock_outcomes(db)
                return await RewardSettlementRepository(db).close((quote, row["epoch"]), *evidence)
        except LEDGER_ERRORS as exc:
            return ledger_stopped(exc)

    async def _evidence(self, row: dict) -> tuple[str, int] | str:
        """Return the verified outcome with its slot, or the word that names what is missing."""
        try:
            genesis, receipt, tip = await asyncio.to_thread(self._fetch, row["signature"])
        except RECEIPT_ERRORS:
            return "rpc_unverified"
        if not genesis == self.config.trusted_genesis_hash == MAINNET:
            return "wrong_network"
        if receipt is None:
            return "not_finalized"
        try:
            if receipt["meta"]["err"] is not None:
                kind, slot = "failed", self._signed_slot(receipt, row)[0]
            else:
                kind, slot = "settled", self._verified_slot(receipt, row)
        except RECEIPT_ERRORS:
            return "receipt_mismatch"
        # INVARIANT(usdt-pilot): a recorded slot ahead of the chain stops every later audit.
        if type(tip) is not int or slot > tip:
            return "rpc_unverified"
        return kind, slot

    def _fetch(self, signature: str) -> tuple[str, dict | None, object]:
        endpoint = str(self.config.rpc_endpoint)
        genesis = rpc_call(self.client, endpoint, "getGenesisHash", [])
        options = {
            "encoding": "base64",
            "commitment": "finalized",
            "maxSupportedTransactionVersion": 0,
        }
        receipt = rpc_call(self.client, endpoint, "getTransaction", [signature, options])
        if receipt is None:
            return genesis, None, None
        # Read after the receipt, so an honest node cannot answer with an older slot.
        tip = rpc_call(self.client, endpoint, "getSlot", [{"commitment": "finalized"}])
        return genesis, receipt, tip

    @staticmethod
    def _signed_slot(receipt: dict, row: dict) -> tuple[int, SignedCandidate]:
        """Raise unless the receipt carries the claimed signed bytes."""
        slot = receipt["slot"]
        wire, encoding = receipt["transaction"]
        if type(slot) is not int or not 0 < slot < 2**63 or encoding != "base64":
            raise ValueError
        # The digest covers the signature and the message.
        candidate = parse_signed_candidate(wire)
        if candidate.transaction_digest != row["transaction_digest"]:
            raise ValueError
        return slot, candidate

    @staticmethod
    def _verified_slot(receipt: dict, row: dict) -> int:
        """Raise unless the signed bytes, both accounts and both deltas are the claimed ones."""
        slot, candidate = RewardSettlementService._signed_slot(receipt, row)
        message = Message.from_bytes(candidate.message_bytes)
        source, _, destination, _ = message.instructions[0].accounts
        owners = {source: row["payer"], destination: row["wallet"]}
        before = RewardSettlementService._balances(receipt["meta"]["preTokenBalances"], owners)
        after = RewardSettlementService._balances(receipt["meta"]["postTokenBalances"], owners)
        amount = int(row["usdt_raw"])
        spent = before[source] - after[source]
        if spent != amount or after[destination] - before[destination] != amount:
            raise ValueError
        return slot

    @staticmethod
    def _balances(values: list, owners: dict[int, str]) -> dict[int, int]:
        if len(values) != len(owners):
            raise ValueError
        amounts = {}
        for value in values:
            item = TokenBalance.model_validate(value)
            found = (item.mint, item.program_id, item.token_amount.decimals, item.owner)
            if found != (USDT_MINT, str(TOKEN_PROGRAM_ID), 6, owners[item.account_index]):
                raise ValueError
            amounts[item.account_index] = int(item.token_amount.amount)
        if amounts.keys() != owners.keys():
            raise ValueError
        return amounts
