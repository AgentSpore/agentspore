"""Private assessment only. Disabled independently of real payment settings."""

from collections.abc import AsyncIterator
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, Response
from fastapi.exceptions import RequestValidationError
from sqlalchemy.exc import SQLAlchemyError

from app.api.deps import CurrentUser, DatabaseSession, get_admin_user
from app.core.config import get_settings
from app.models.user import User
from app.repositories.recipient_profile_repo import RecipientRepository
from app.schemas.recipient_profile import (
    Asset,
    PreviewReceipt,
    ProfileInput,
    RecipientProfile,
    ReservePreview,
    ReviewInput,
    ReviewQueue,
    ReviewScope,
)
from app.services.recipient_profile import RecipientService
from app.services.recipient_reservation import RecipientReservation

PRIVATE = {"Cache-Control": "private, no-store"}
PROFILE = "/users/me/recipient-profile"
REVIEW = "/admin/recipient-reviews/{agent_id}/{asset}"


async def private(response: Response) -> AsyncIterator[None]:
    if not get_settings().recipient_preview_enabled:
        raise HTTPException(404, "Not found", headers=PRIVATE)
    response.headers.update(PRIVATE)
    try:
        yield
    except HTTPException as exc:
        exc.headers = {**(exc.headers or {}), **PRIVATE}
        raise
    except RequestValidationError:
        raise HTTPException(422, "Invalid profile or review", headers=PRIVATE) from None
    except SQLAlchemyError:
        raise HTTPException(503, "Preview unavailable", headers=PRIVATE) from None


def service(db: DatabaseSession) -> RecipientService:
    return RecipientService(RecipientRepository(db))


router = APIRouter(dependencies=[Depends(private)], include_in_schema=False)
Service = Annotated[RecipientService, Depends(service)]
Admin = Annotated[User, Depends(get_admin_user)]


@router.get(PROFILE)
async def read(user: CurrentUser, svc: Service) -> RecipientProfile:
    return await svc.read(user.id)


@router.put(PROFILE)
async def replace(user: CurrentUser, svc: Service, body: ProfileInput) -> RecipientProfile:
    return await svc.replace(user.id, body.version, body)


@router.delete(PROFILE)
async def clear(
    user: CurrentUser, svc: Service, version: Annotated[int, Query(ge=0, le=2**53 - 1)]
) -> RecipientProfile:
    return await svc.replace(user.id, version, None)


@router.get(REVIEW)
async def scope(agent_id: UUID, asset: Asset, admin: Admin, svc: Service) -> ReviewScope:
    return await svc.scope(agent_id, asset, admin.id)


@router.put(REVIEW, status_code=204)
async def review(
    agent_id: UUID, asset: Asset, body: ReviewInput, admin: Admin, svc: Service
) -> None:
    await svc.review(agent_id, asset, admin.id, body)


@router.get("/admin/recipient-reviews")
async def queue(
    admin: Admin,
    svc: Service,
    offset: Annotated[int, Query(ge=0, le=2**31 - 1)] = 0,
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
) -> ReviewQueue:
    return await svc.queue(admin.id, offset, limit)


@router.post(PROFILE + "/reservations")
async def reserve(user: CurrentUser, db: DatabaseSession, body: ReservePreview) -> PreviewReceipt:
    if not get_settings().recipient_reservation_preview_enabled:
        raise HTTPException(404, "Not found")
    return await RecipientReservation(db).reserve(user.id, body)
