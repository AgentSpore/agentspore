"""Deliver the signed bytes of a claimed USDT attempt. Writes nothing to the ledger."""

import asyncio
import time
from typing import Any

import httpx
from loguru import logger

from app.services.payout_delivery_service import RECEIPT_ERRORS, rpc_call


class RewardSendService:
    """Resend one signed transaction: the same signature can execute only once."""

    pause_seconds = 2
    # Well below the time `expire` waits after the attempt deadline.
    limit_seconds = 90

    def __init__(self, client: httpx.Client, endpoint: str) -> None:
        self.client = client
        self.endpoint = endpoint
        self.clock = time.monotonic
        self.pause = asyncio.sleep

    async def deliver(self, wire: str, signature: str, last_valid_block_height: int) -> str:
        """Return `submitted` once the node has the signature, otherwise `pending`."""
        acknowledged = False
        options = {
            "encoding": "base64",
            "skipPreflight": False,
            "preflightCommitment": "finalized",
            "maxRetries": 0,
        }
        ends = self.clock() + self.limit_seconds
        try:
            # The clock check counts the pauses; this one also cuts a hanging call.
            async with asyncio.timeout(self.limit_seconds):
                while self.clock() < ends:
                    reply = await self._call("sendTransaction", [wire, options])
                    acknowledged = acknowledged or reply == signature
                    if await self._seen(signature):
                        return "submitted"
                    height = await self._call("getBlockHeight", [{"commitment": "confirmed"}])
                    if type(height) is int and height > last_valid_block_height:
                        break
                    await self.pause(self.pause_seconds)
        except TimeoutError:
            logger.warning("USDT resend reached its time limit")
        return "submitted" if acknowledged else "pending"

    async def _seen(self, signature: str) -> bool:
        found = await self._call("getSignatureStatuses", [[signature]])
        try:
            (status,) = found["value"]
            return status["confirmationStatus"] in ("confirmed", "finalized")
        except RECEIPT_ERRORS:
            return False

    async def _call(self, method: str, params: list) -> Any:
        """Return the result, or None: a failed call proves nothing."""
        try:
            return await asyncio.to_thread(rpc_call, self.client, self.endpoint, method, params)
        except RECEIPT_ERRORS as exc:
            logger.debug("USDT resend call failed: {} {}", method, type(exc).__name__)
            return None
