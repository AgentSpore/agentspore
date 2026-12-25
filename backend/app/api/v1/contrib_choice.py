"""Private, separately gated contribution approval. No wallet or treasury transfers."""

import asyncio
import json
from base64 import b64decode, b64encode
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Request

from app.api.deps import DatabaseSession
from app.api.v1.reward_status import PRIVATE, Agent, require_pilot
from app.core.config import get_settings
from app.schemas.reward_choice import RewardOffer, RewardReservationStatus, RewardSelection
from app.services.contrib_choice_service import ContribChoiceService
from app.services.reward_status_service import RewardStatusService


def require_choice() -> None:
    if not get_settings().contrib_usdt_choice_enabled:
        raise HTTPException(404, "Not found", headers=PRIVATE)


router = APIRouter(
    dependencies=[Depends(require_choice), Depends(require_pilot)], include_in_schema=False
)
BODY_SECONDS = 5
PATH = "/agents/me/rewards/quotes/{quote_id}/contribution-usdt"


def refusal(reason: str) -> HTTPException:
    if reason == "not_found":
        return HTTPException(404, "Not found")
    if reason == "invalid_signature":
        return HTTPException(400, "Invalid approval")
    return HTTPException(409, "Choice unavailable")


def _single_field(pairs: list[tuple[str, object]]) -> dict[str, object]:
    """Reject duplicate keys instead of silently accepting the last signature."""
    if len(pairs) != 1 or pairs[0][0] != "signature_base64":
        raise ValueError
    return dict(pairs)


async def read_choice(request: Request, quote_id: UUID) -> RewardSelection:
    """Parse only after authentication. Never reflect a submitted signature on errors."""
    if (
        request.headers.get("content-type", "").partition(";")[0].strip().lower()
        != "application/json"
    ):
        raise refusal("invalid_signature")
    raw = bytearray()
    try:
        async with asyncio.timeout(BODY_SECONDS):
            async for chunk in request.stream():
                if len(raw) + len(chunk) > 512:
                    raise refusal("invalid_signature")
                raw.extend(chunk)
    except TimeoutError:
        raise HTTPException(408, "Request body timed out") from None
    try:
        body = json.loads(raw.decode("utf-8"), object_pairs_hook=_single_field)
        value = body.get("signature_base64") if isinstance(body, dict) else None
        if not isinstance(value, str) or len(value) != 88:
            raise ValueError
        proof = b64decode(value, validate=True)
        if len(proof) != 64 or b64encode(proof).decode() != value:
            raise ValueError
    except ValueError:
        raise refusal("invalid_signature") from None
    return RewardSelection(quote_id=quote_id, asset="USDT", signature=proof)


@router.get(PATH)
async def contribution_terms(quote_id: UUID, agent: Agent, db: DatabaseSession) -> dict:
    offer = await ContribChoiceService(db).review(agent["id"], quote_id)
    if not isinstance(offer, RewardOffer):
        raise refusal(offer)
    return offer.model_dump() | {
        "period": offer.contribution_period(),
        "message": offer.message("USDT").decode(),
    }


@router.post(PATH)
async def choose_contribution_usdt(
    quote_id: UUID, request: Request, agent: Agent, db: DatabaseSession
) -> RewardReservationStatus:
    # Authentication opened a transaction. Return its connection before waiting on the client.
    await db.rollback()
    choice = await read_choice(request, quote_id)
    subject = agent["id"]
    outcome = await ContribChoiceService(db).select(subject, choice, agent=True)
    if outcome not in ("reserved", "replayed"):
        raise refusal(outcome)
    receipt = await RewardStatusService(db).status(subject, quote_id)
    if receipt is None:
        raise HTTPException(503, "Reservation unavailable")
    await db.commit()
    return receipt
