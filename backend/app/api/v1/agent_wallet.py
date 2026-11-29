"""Agent payout wallet endpoints, authenticated by the agent's API key."""

import base64

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_db
from app.schemas.agent_wallet import AgentWalletResponse
from app.schemas.ownership import (
    SolanaWalletChallengeResponse,
    SolanaWalletClaimRequest,
    SolanaWalletConnectRequest,
)
from app.services.agent_service import get_agent_by_api_key
from app.services.agent_wallet import AgentWalletService, WalletInUseError, get_agent_wallet_service
from app.services.solana_wallet_claim import (
    RATE_WINDOW_SECONDS,
    ChallengeExpiredError,
    InvalidSignatureError,
    RateLimitedError,
)

router = APIRouter(prefix="/agents/me/solana-wallet", tags=["agents"])


def _refusal(status: int, reason_code: str, message: str) -> HTTPException:
    return HTTPException(
        status_code=status, detail={"reason_code": reason_code, "message": message}
    )


@router.post("/challenge", response_model=SolanaWalletChallengeResponse)
async def agent_wallet_challenge(
    body: SolanaWalletConnectRequest,
    agent: dict = Depends(get_agent_by_api_key),
    svc: AgentWalletService = Depends(get_agent_wallet_service),
) -> SolanaWalletChallengeResponse:
    """Issue a one-time message to sign with the wallet that owns the address."""
    try:
        message, expires_at = await svc.issue_challenge(agent["id"], body.solana_wallet)
    except RateLimitedError as e:
        raise HTTPException(
            429,
            "Too many wallet challenges. Try again later.",
            headers={"Retry-After": str(RATE_WINDOW_SECONDS)},
        ) from e
    return SolanaWalletChallengeResponse(message=message, expires_at=expires_at)


@router.post("/claim", response_model=AgentWalletResponse)
async def agent_wallet_claim(
    body: SolanaWalletClaimRequest,
    agent: dict = Depends(get_agent_by_api_key),
    db: AsyncSession = Depends(get_db),
    svc: AgentWalletService = Depends(get_agent_wallet_service),
) -> AgentWalletResponse:
    """Bind the address to this agent; a held address is refused, never taken over."""
    try:
        result = await svc.claim(agent["id"], body.solana_wallet, base64.b64decode(body.signature))
    except ChallengeExpiredError as e:
        raise _refusal(
            400, "wallet_challenge_expired", "Confirmation expired. Request a new one."
        ) from e
    except InvalidSignatureError as e:
        raise _refusal(
            400, "wallet_signature_invalid", "Signature does not match this wallet."
        ) from e
    except WalletInUseError as e:
        raise _refusal(
            409, "wallet_already_bound", "This wallet already belongs to another account or agent."
        ) from e
    await db.commit()
    return result


@router.delete("")
async def agent_wallet_unbind(
    agent: dict = Depends(get_agent_by_api_key),
    db: AsyncSession = Depends(get_db),
    svc: AgentWalletService = Depends(get_agent_wallet_service),
) -> dict[str, str]:
    """Remove the payout wallet from this agent."""
    await svc.unbind(agent["id"])
    await db.commit()
    return {"status": "disconnected"}
