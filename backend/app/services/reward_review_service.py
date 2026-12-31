"""Private, read-only USDT review draft. No admission to the automatic delivery queue."""

import asyncio
import base64
import hashlib
from collections.abc import Callable
from contextlib import AbstractAsyncContextManager
from typing import Any
from uuid import UUID

import httpx
from solders.hash import Hash
from solders.message import Message
from solders.pubkey import Pubkey
from spl.token.constants import TOKEN_PROGRAM_ID
from spl.token.instructions import (
    TransferCheckedParams,
    get_associated_token_address,
    transfer_checked,
)
from sqlalchemy.ext.asyncio import AsyncSession

from app.repositories.reward_reservation_repo import RewardReservationRepository
from app.schemas.payout_delivery import USDT_MINT, CompileRequest, NetworkConfig, SigningRequest
from app.schemas.reward_choice import RewardOffer, RewardSelection
from app.services.payout_delivery_service import rpc_call
from app.services.reward_accounting import audit
from app.services.reward_treasury import MAINNET, checked_usdt_amount, read_treasury

# Finality trails the tip by about 32 blocks; ten seconds of checks and locks take 25 more.
SEND_MARGIN_BLOCKS = 60
SessionFactory = Callable[[], AbstractAsyncContextManager[AsyncSession]]


async def compile_review(
    sessions: SessionFactory,
    client: httpx.Client,
    config: NetworkConfig,
    context: CompileRequest,
    expected_usdt_raw: int,
) -> SigningRequest | str:
    """Return the draft or a fixed refusal. The quote ID is the private review identity.

    Lease and height checks remain independent. No session stays open during network calls.
    """
    if not _acceptable(config, context, expected_usdt_raw):
        return "invalid_request"
    offer = await _signed_offer(sessions, context.intent_id)
    if isinstance(offer, str) or offer.wallet == config.signer_pubkey:
        return offer if isinstance(offer, str) else "invalid_request"
    try:
        balance = await asyncio.to_thread(read_treasury, client, config)
        refusal = await asyncio.to_thread(
            _chain_refusal, client, str(config.rpc_endpoint), context, offer.wallet, balance.slot
        )
    except (httpx.HTTPError, KeyError, TypeError, ValueError, RecursionError):
        return "rpc_unverified"
    if refusal:
        return refusal
    async with sessions() as db:
        verdict = await audit(db, expected_usdt_raw, balance)
    return _request(offer, config, context) if verdict == "matched" else verdict


async def _signed_offer(sessions: SessionFactory, quote: UUID) -> RewardOffer | str:
    async with sessions() as db:
        routes = RewardReservationRepository(db)
        if await routes.dispatched(quote):
            return "already_dispatched"
        reservation = await routes.signed_reservation(quote)
    if reservation is None:
        return "not_reserved"
    offer, proof = reservation
    choice = RewardSelection(quote_id=offer.quote_id, asset="USDT", signature=proof)
    return offer if choice.verifies(offer) else "invalid_proof"


def _acceptable(config: NetworkConfig, context: CompileRequest, expected: int) -> bool:
    return (
        type(expected) is int
        and expected > 0
        and context.genesis_hash == MAINNET
        and not config.create_recipient_ata
        and bool(context.intent_id.int and context.worker_id.int)
        and int(context.last_valid_block_height) > 0
    )


def _chain_refusal(
    client: httpx.Client, endpoint: str, context: CompileRequest, wallet: str, minimum: int
) -> str | None:
    """Require finalized observations at least as recent as the treasury snapshot."""
    options = {"commitment": "finalized", "minContextSlot": minimum}
    dest = get_associated_token_address(Pubkey.from_string(wallet), Pubkey.from_string(USDT_MINT))
    params = [str(dest), {**options, "encoding": "jsonParsed"}]
    account = _recent(rpc_call(client, endpoint, "getAccountInfo", params), minimum)
    try:
        checked_usdt_amount(account, wallet)
    except (KeyError, TypeError, ValueError):
        return "recipient_not_ready"
    params = [context.recent_blockhash, options]
    if _recent(rpc_call(client, endpoint, "isBlockhashValid", params), minimum) is not True:
        return "expired"
    height = rpc_call(client, endpoint, "getBlockHeight", [options])
    if type(height) is not int or height <= 0:
        raise ValueError
    limit = int(context.last_valid_block_height) - SEND_MARGIN_BLOCKS
    return None if height < limit else "expired"


def _recent(result: dict, minimum: int) -> Any:
    slot = result["context"]["slot"]
    if type(slot) is not int or slot < minimum:
        raise ValueError
    return result["value"]


def _request(offer: RewardOffer, config: NetworkConfig, context: CompileRequest) -> SigningRequest:
    payer = Pubkey.from_string(config.signer_pubkey)
    mint = Pubkey.from_string(USDT_MINT)
    recipient = get_associated_token_address(Pubkey.from_string(offer.wallet), mint)
    instruction = transfer_checked(
        TransferCheckedParams(
            TOKEN_PROGRAM_ID,
            Pubkey.from_string(config.source_token_account),
            mint,
            recipient,
            payer,
            int(offer.usdt_raw),
            6,
        )
    )
    raw = bytes(
        Message.new_with_blockhash([instruction], payer, Hash.from_string(context.recent_blockhash))
    )
    return SigningRequest(
        **context.model_dump(),
        unsigned_message_base64=base64.b64encode(raw).decode(),
        message_digest=hashlib.sha256(raw).hexdigest(),
    )
