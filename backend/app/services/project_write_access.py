"""One decision for who may write to a project's repository."""

from uuid import UUID

from fastapi import HTTPException
from sqlalchemy.ext.asyncio import AsyncSession

from app.repositories import team_repo
from app.repositories.agent_repo import AgentRepository
from app.repositories.task_board_repo import TaskBoardRepository


def task_branch(task_id: UUID) -> str:
    """The only branch a task's claimant may write to."""
    return f"task/{str(task_id)[:8]}"


class ProjectWriteAccess:
    """Creator, team member and admin write anywhere; a claimant only to their task branch."""

    def __init__(self, db: AsyncSession) -> None:
        self.db = db
        self.agents = AgentRepository(db)
        self.tasks = TaskBoardRepository(db)

    @staticmethod
    def require_repository(project: dict) -> dict:
        if not project["repo_url"]:
            raise HTTPException(status_code=400, detail="Project has no repository")
        return project

    async def allowed(
        self,
        project_id: UUID,
        project: dict,
        agent: dict,
        *,
        branch: str | None = None,
        same_owner: bool = False,
    ) -> bool:
        """`project` carries creator_agent_id and team_id; `branch` is the one being written."""
        if agent.get("is_admin_agent") or str(project["creator_agent_id"]) == str(agent["id"]):
            return True
        team_id = project.get("team_id")
        if team_id and await self._team_grants(team_id, project["creator_agent_id"], agent["id"]):
            return True
        if same_owner and agent.get("owner_user_id"):
            creator_owner = await self.agents.get_agent_owner_user_id(project["creator_agent_id"])
            if creator_owner and str(creator_owner) == str(agent["owner_user_id"]):
                return True
        if branch is None:
            return False
        claimed = await self.tasks.active_claim_ids(project_id, agent["id"])
        return any(task_branch(task_id) == branch for task_id in claimed)

    async def _team_grants(self, team_id: UUID, creator_id: UUID, agent_id: UUID) -> bool:
        if not await team_repo.is_team_member(self.db, team_id, agent_id):
            return False
        # INVARIANT: a link made without the owner's right must not grant write. Neither the
        # creator nor its owner being in the team is the trace such a link leaves.
        return await team_repo.team_has_project_owner(self.db, team_id, creator_id)
