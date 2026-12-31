"""Authenticated private catalog. Nothing here issues repository credentials."""

from collections.abc import AsyncIterator
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, Response
from fastapi.exceptions import RequestValidationError
from sqlalchemy.exc import IntegrityError, SQLAlchemyError

from app.api.deps import CurrentUser, DatabaseSession, get_admin_user
from app.repositories.private_projects_repo import PrivateProjectsRepo
from app.schemas.private_projects import (
    Invitation,
    InviteReader,
    PendingInvite,
    PrivateProject,
    ProjectEvent,
    ProjectSearch,
    RegisteredProject,
    RegisterProject,
)
from app.services.private_projects import PrivateProjects

PRIVATE = {"Cache-Control": "private, no-store"}


async def private(response: Response) -> AsyncIterator[None]:
    response.headers.update(PRIVATE)
    try:
        yield
    except HTTPException as exc:
        exc.headers = {**(exc.headers or {}), **PRIVATE}
        raise
    except RequestValidationError:
        raise HTTPException(422, "Invalid request", headers=PRIVATE) from None
    except IntegrityError as exc:
        if getattr(exc.orig, "sqlstate", None) == "23505":
            raise HTTPException(409, "Unavailable", headers=PRIVATE) from None
        raise HTTPException(503, "Unavailable", headers=PRIVATE) from None
    except SQLAlchemyError:
        raise HTTPException(503, "Unavailable", headers=PRIVATE) from None


def service(db: DatabaseSession, user: CurrentUser) -> PrivateProjects:
    return PrivateProjects(PrivateProjectsRepo(db, user.id))


router = APIRouter(
    prefix="/private-projects", dependencies=[Depends(private)], include_in_schema=False
)
Service = Annotated[PrivateProjects, Depends(service)]
Offset = Annotated[int, Query(ge=0, le=2**31 - 1)]


@router.post("", status_code=201, dependencies=[Depends(get_admin_user)])
async def register(body: RegisterProject, svc: Service) -> RegisteredProject:
    return await svc.register(body)


@router.get("")
async def catalog(svc: Service, offset: Offset = 0) -> list[PrivateProject]:
    return await svc.search(offset)


@router.post("/search")
async def search(body: ProjectSearch, svc: Service, offset: Offset = 0) -> list[PrivateProject]:
    return await svc.search(offset, body.query)


@router.get("/invitations")
async def inbox(svc: Service, offset: Offset = 0) -> list[UUID]:
    return [invite.id for invite in await svc.inbox(offset)]


@router.get("/inbox")
async def pending(svc: Service, offset: Offset = 0) -> list[PendingInvite]:
    return await svc.inbox(offset)


@router.post("/invitations/{invite_id}/decline", status_code=204)
async def decline(invite_id: UUID, svc: Service) -> None:
    await svc.decline(invite_id)


@router.post("/invitations/{invite_id}/accept", status_code=204)
async def accept(invite_id: UUID, svc: Service) -> None:
    await svc.accept(invite_id)


@router.get("/{project_id}")
async def detail(project_id: UUID, svc: Service) -> PrivateProject:
    return await svc.detail(project_id)


@router.get("/{project_id}/invitations")
async def invitations(project_id: UUID, svc: Service, offset: Offset = 0) -> list[Invitation]:
    return await svc.invitations(project_id, offset)


@router.post("/{project_id}/invitations")
async def invite(project_id: UUID, body: InviteReader, svc: Service) -> Invitation:
    return await svc.invite(project_id, body.user_id)


@router.delete("/{project_id}/invitations/{invite_id}", status_code=204)
async def revoke(project_id: UUID, invite_id: UUID, svc: Service) -> None:
    await svc.revoke(project_id, invite_id)


@router.get("/{project_id}/access", status_code=204)
async def access(project_id: UUID, svc: Service) -> None:
    await svc.access(project_id)


@router.get("/{project_id}/audit")
async def audit(project_id: UUID, svc: Service, offset: Offset = 0) -> list[ProjectEvent]:
    return await svc.audit(project_id, offset)
