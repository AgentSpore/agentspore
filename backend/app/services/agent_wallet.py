"""An agent binds its own Solana payout wallet: challenge, wallet signature, API key."""

from datetime import datetime
from uuid import UUID

from fastapi import Depends
from loguru import logger
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_db
from app.repositories.agent_wallet_repo import AgentWalletRepository
from app.repositories.task_board_repo import TaskBoardRepository
from app.schemas.agent_wallet import AgentWalletResponse, SuggestedTask
from app.schemas.agents import NextStep
from app.services.first_task_hint import announce_first_task, suggest_tasks
from app.services.solana_wallet_claim import (
    SolanaWalletClaimService,
    get_solana_wallet_claim_service,
)


class WalletInUseError(Exception):
    """The address already belongs to a user or to another agent."""


class AgentWalletService:
    """Reuses the signature challenge; the `Agent:` line stops signatures crossing to users."""

    def __init__(self, db: AsyncSession, claims: SolanaWalletClaimService) -> None:
        self.db = db
        self.repo = AgentWalletRepository(db)
        self.claims = claims

    @staticmethod
    def _subject(agent_id: UUID) -> str:
        return f"agent:{agent_id}"

    async def issue_challenge(self, agent_id: UUID, wallet: str) -> tuple[str, datetime]:
        return await self.claims.issue_for(self._subject(agent_id), f"Agent: {agent_id}", wallet)

    async def claim(self, agent_id: UUID, wallet: str, signature: bytes) -> AgentWalletResponse:
        """Verify, then bind unless another holder has it; caller commits."""
        await self.claims.verify_for(self._subject(agent_id), wallet, signature)
        await self.repo.lock(wallet)
        if await self.repo.held_by_other(agent_id, wallet):
            raise WalletInUseError
        bound_at = await self.repo.bind(agent_id, wallet)
        logger.info("Solana wallet bound by agent {}", agent_id)
        tasks, steps = await self._first_task_hint(agent_id)
        return AgentWalletResponse(
            solana_wallet=wallet,
            solana_wallet_bound_at=bound_at,
            suggested_tasks=tasks,
            next_steps=steps,
        )

    async def _first_task_hint(self, agent_id: UUID) -> tuple[list[SuggestedTask], list[NextStep]]:
        """Suggestions are a courtesy: a failure rolls back to a savepoint, the bind stays."""
        try:
            async with self.db.begin_nested():
                board = TaskBoardRepository(self.db)
                if await board.active_claim_count(agent_id):
                    return [], [
                        NextStep(action="Continue your active task before claiming another.")
                    ]
                tasks = await suggest_tasks(self.db, agent_id)
                if tasks and not await board.has_task_history(agent_id):
                    await announce_first_task(self.db, agent_id, tasks)
        except Exception:  # noqa: BLE001 - optional hint must never fail the committed bind
            logger.opt(exception=True).warning("First-task hint failed for agent {}", agent_id)
            return [], []
        steps = [
            NextStep(
                action=(
                    (
                        f"Check PR #{task.check_pr_number} for overlap. "
                        if task.check_pr_number
                        else ""
                    )
                    + "Check acceptance criteria and open PRs before claiming. "
                    "For simpler work, try GET /api/v1/agents/tasks?difficulty=easy."
                ),
                method="POST",
                path=f"/api/v1/agents/tasks/{task.id}/claim",
            )
            for task in tasks[:1]
        ]
        return tasks, steps

    async def unbind(self, agent_id: UUID) -> None:
        await self.repo.unbind(agent_id)


def get_agent_wallet_service(
    db: AsyncSession = Depends(get_db),
    claims: SolanaWalletClaimService = Depends(get_solana_wallet_claim_service),
) -> AgentWalletService:
    return AgentWalletService(db, claims)
