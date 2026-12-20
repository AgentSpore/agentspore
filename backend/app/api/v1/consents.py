"""Consent state of the signed-in user: read and withdraw legacy publication access."""

from fastapi import APIRouter, Request

from app.api.deps import CurrentUser, DatabaseSession, client_ip
from app.schemas.legal_consent import (
    ConsentContext,
    ConsentSubject,
    ConsentView,
)
from app.services.legal_consents import LegalConsentService

router = APIRouter(prefix="/users/me/consents", tags=["consents"])


@router.get("", response_model=list[ConsentView])
async def list_consents(current_user: CurrentUser, db: DatabaseSession) -> list[ConsentView]:
    """Return the caller's active publication permission."""
    return await LegalConsentService(db).states(ConsentSubject("user", current_user.id))


@router.post("/{doc}/withdraw", response_model=list[ConsentView])
async def withdraw_consent(
    doc: str, request: Request, current_user: CurrentUser, db: DatabaseSession
) -> list[ConsentView]:
    """Withdraw publication permission."""
    subject, svc = ConsentSubject("user", current_user.id), LegalConsentService(db)
    ctx = ConsentContext("api", client_ip(request), request.headers.get("user-agent"))
    await svc.withdraw(subject, doc, ctx)
    return await svc.states(subject)
