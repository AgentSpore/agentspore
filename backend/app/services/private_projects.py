"""Human readers receive metadata only. GitHub membership is managed separately."""

from uuid import UUID

from fastapi import HTTPException

from app.repositories.private_projects_repo import PrivateProjectsRepo
from app.schemas.private_projects import Invitation, PrivateProject, RegisterProject


class PrivateProjects:
    def __init__(self, repo: PrivateProjectsRepo) -> None:
        self.repo = repo

    async def register(self, body: RegisterProject) -> PrivateProject:
        if not await self.repo.active(body.owner_id):
            raise HTTPException(404, "Not found")
        return await self.repo.register(body)

    async def search(self, offset: int, query: str = "") -> list[PrivateProject]:
        return await self.repo.accessible(None, query, offset)

    async def detail(self, project: UUID) -> PrivateProject:
        found = await self.repo.accessible(project, "", 0)
        if not found:
            raise HTTPException(404, "Not found")
        return found[0]

    async def inbox(self, offset: int) -> list[UUID]:
        return await self.repo.inbox(offset)

    async def invitations(self, project: UUID, offset: int) -> list[Invitation]:
        if not await self.repo.owner(project):
            raise HTTPException(404, "Not found")
        return await self.repo.invitations(project, offset)

    async def invite(self, project: UUID, reader: UUID) -> Invitation:
        if (
            not await self.repo.owner(project)
            or reader == self.repo.actor
            or not await self.repo.active(reader)
        ):
            raise HTTPException(404, "Not found")
        return await self.repo.invite(project, reader)

    async def accept(self, invite: UUID) -> None:
        if not await self.repo.accept(invite):
            raise HTTPException(404, "Not found")

    async def revoke(self, project: UUID, invite: UUID) -> None:
        if not await self.repo.owner(project) or not await self.repo.revoke(project, invite):
            raise HTTPException(404, "Not found")
