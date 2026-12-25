"""Private, read-only USDT review draft. No admission to the automatic delivery queue."""

import asyncio
import base64
import hashlib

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


async def compile_review(
    db: AsyncSession,
    client: httpx.Client,
    config: NetworkConfig,
    context: CompileRequest,
    expected_usdt_raw: int,
) -> SigningRequest | None:
    """Use quote_id as the private review identity. Lease and height checks remain independent."""
    if type(expected_usdt_raw) is not int or expected_usdt_raw <= 0:
        return None
    offer = await _verified_choice(db, config, context)
    if offer is None:
        return None
    try:
        balance = await asyncio.to_thread(read_treasury, client, config)
        ready = await asyncio.to_thread(
            _ready, client, str(config.rpc_endpoint), context, offer.wallet, balance.slot
        )
    except (httpx.HTTPError, KeyError, TypeError, ValueError, RecursionError):
        return None
    if not ready:
        return None
    if await audit(db, expected_usdt_raw, balance) != "matched":
        return None
    return _request(offer, config, context)


async def _verified_choice(
    db: AsyncSession, config: NetworkConfig, context: CompileRequest
) -> RewardOffer | None:
    if context.genesis_hash != MAINNET or config.create_recipient_ata:
        return None
    if (
        not context.intent_id.int
        or not context.worker_id.int
        or not int(context.last_valid_block_height)
    ):
        return None
    reservation = await RewardReservationRepository(db).signed_reservation(context.intent_id)
    if reservation is None:
        return None
    offer, proof = reservation
    selection = RewardSelection(quote_id=offer.quote_id, asset="USDT", signature=proof)
    if not selection.verifies(offer) or offer.wallet == config.signer_pubkey:
        return None
    return offer


def _ready(
    client: httpx.Client, endpoint: str, context: CompileRequest, wallet: str, minimum: int
) -> bool:
    """Require finalized observations at least as recent as the treasury snapshot."""
    options = {"commitment": "finalized", "minContextSlot": minimum}
    dest = get_associated_token_address(Pubkey.from_string(wallet), Pubkey.from_string(USDT_MINT))
    account = rpc_call(
        client,
        endpoint,
        "getAccountInfo",
        [
            str(dest),
            {**options, "encoding": "jsonParsed"},
        ],
    )
    slot = account["context"]["slot"]
    if type(slot) is not int or slot < minimum:
        return False
    checked_usdt_amount(account["value"], wallet)
    valid = rpc_call(client, endpoint, "isBlockhashValid", [context.recent_blockhash, options])
    observed = valid["context"]["slot"]
    if type(observed) is not int or observed < minimum or valid["value"] is not True:
        return False
    height = rpc_call(client, endpoint, "getBlockHeight", [options])
    return type(height) is int and 0 < height < int(context.last_valid_block_height)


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
