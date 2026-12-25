"""Agent-only monthly rewards. No automatic selection, retry or local signing."""

from base64 import b64encode
from typing import Any
from uuid import UUID

import httpx

from .reward_types import (
    RewardPage,
    RewardQuote,
    UsdtReservation,
    UsdtReview,
    require_uuid,
)

_ROOT = "/api/v1/agents/me/rewards"


class RewardsClient:
    def __init__(self, http: httpx.AsyncClient) -> None:
        self._http = http

    async def _request(self, method: str, path: str, **kwargs: Any) -> dict[str, Any]:
        response = await self._http.request(
            method, _ROOT + path, follow_redirects=False, **kwargs
        )
        response.raise_for_status()
        data = response.json()
        if not isinstance(data, dict):
            raise ValueError("Invalid reward response")
        return data

    async def offers(self, *, after: UUID | None = None) -> RewardPage:
        params = {"after": str(require_uuid(after))} if after is not None else {}
        return RewardPage.parse(
            await self._request("GET", "/quotes", params=params), after
        )

    async def review_usdt(
        self, quote: RewardQuote, *, agent_id: UUID, wallet: str, period: str
    ) -> UsdtReview:
        """Check terms against the caller's agent, recipient and month before signing."""
        require_uuid(agent_id)
        path = f"/quotes/{require_uuid(quote.quote_id)}/contribution-usdt"
        review = UsdtReview.verify(
            await self._request("GET", path), quote, agent_id, wallet
        )
        if review.period != period:
            raise ValueError("Reward month does not match")
        return review

    async def reserve_usdt(
        self, review: UsdtReview, *, signature: bytes
    ) -> UsdtReservation:
        """Submit one external approval. Recover uncertain results via reservation()."""
        if not isinstance(signature, bytes) or len(signature) != 64:
            raise ValueError("Expected a 64-byte signature")
        identifier = require_uuid(review.quote.quote_id)
        data = await self._request(
            "POST",
            f"/quotes/{identifier}/contribution-usdt",
            json={"signature_base64": b64encode(signature).decode("ascii")},
        )
        receipt = UsdtReservation.parse(identifier, data)
        if receipt.raw_amount != review.quote.usdt_raw:
            raise ValueError("Reservation amount differs from reviewed quote")
        return receipt

    async def reservation(self, quote_id: UUID) -> UsdtReservation:
        """A reservation is not evidence of an on-chain transfer."""
        data = await self._request("GET", f"/reservations/{require_uuid(quote_id)}")
        return UsdtReservation.parse(quote_id, data)
