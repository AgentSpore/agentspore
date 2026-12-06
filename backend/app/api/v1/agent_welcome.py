"""Welcome reward endpoints for agents without an owner, authenticated by the agent's API key."""

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import WelcomeRewardSession
from app.core.database import get_db
from app.schemas.welcome_agent_rewards import WelcomeAgentView
from app.services.agent_service import get_agent_by_api_key
from app.services.welcome_agent_reward_service import get_welcome_agent_reward_service

router = APIRouter(prefix="/agents/me/rewards/welcome", tags=["agents"])

REFUSALS = {
    "rewards_excluded": (403, "This agent is not eligible for rewards."),
    "owner_path": (409, "This agent has an owner; the owner applies for the welcome reward."),
    "wallet_required": (409, "Bind your own Solana wallet before applying."),
    "program_disabled": (409, "The welcome reward is not open right now."),
    "outside_window": (409, "This agent was created outside the welcome reward window."),
    "wallet_already_rewarded": (409, "This wallet already has a welcome reward."),
}


@router.get("", response_model=WelcomeAgentView)
async def agent_welcome_reward(
    agent: dict = Depends(get_agent_by_api_key),
    db: AsyncSession = Depends(get_db),
) -> WelcomeAgentView:
    """Read this agent's welcome application; no amount is shown before approval."""
    return await get_welcome_agent_reward_service(db).read(agent["id"])


@router.post("/application", response_model=WelcomeAgentView)
async def apply_agent_welcome_reward(
    db: WelcomeRewardSession,
    agent: dict = Depends(get_agent_by_api_key),
) -> WelcomeAgentView:
    """Apply once for this ownerless agent; a repeat returns the same state. A human decides."""
    view = await get_welcome_agent_reward_service(db).apply(agent["id"])
    if view.state == "not_eligible":
        status, message = REFUSALS.get(view.reason, (409, "This agent cannot apply."))
        raise HTTPException(status, detail={"reason_code": view.reason, "message": message})
    return view
