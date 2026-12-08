"""Consent state of the signed-in user: read, grant, withdraw."""

from fastapi import APIRouter, Request

from app.api.deps import CurrentUser, DatabaseSession, client_ip
from app.schemas.legal_consent import (
    ConsentContext,
    ConsentGrantRequest,
    ConsentMethod,
    ConsentSubject,
    ConsentView,
    LegalLang,
)
from app.services.legal_consents import LegalConsentService

router = APIRouter(prefix="/users/me/consents", tags=["consents"])


def _context(request: Request, method: ConsentMethod, lang: LegalLang = "en") -> ConsentContext:
    return ConsentContext(method, lang, client_ip(request), request.headers.get("user-agent"))


@router.get("", response_model=list[ConsentView])
async def list_consents(current_user: CurrentUser, db: DatabaseSession) -> list[ConsentView]:
    """State of the five legal documents for the caller."""
    return await LegalConsentService(db).states(ConsentSubject("user", current_user.id))


@router.post("", response_model=list[ConsentView])
async def grant_consents(
    body: ConsentGrantRequest, request: Request, current_user: CurrentUser, db: DatabaseSession
) -> list[ConsentView]:
    """Grant the listed documents at their current version; already granted ones are skipped."""
    subject, svc = ConsentSubject("user", current_user.id), LegalConsentService(db)
    ctx = _context(request, "form", body.lang)
    await svc.record_missing(subject, tuple(dict.fromkeys(body.docs)), ctx)
    return await svc.states(subject)


@router.post("/{doc}/withdraw", response_model=list[ConsentView])
async def withdraw_consent(
    doc: str, request: Request, current_user: CurrentUser, db: DatabaseSession
) -> list[ConsentView]:
    """Withdraw consent to publication; 409 `use_account_deletion` for the others, 404 unknown."""
    subject, svc = ConsentSubject("user", current_user.id), LegalConsentService(db)
    await svc.withdraw(subject, doc, _context(request, "api"))
    return await svc.states(subject)
