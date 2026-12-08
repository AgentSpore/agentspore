"""Consent log and legal-document reference models."""

from dataclasses import dataclass
from datetime import datetime
from typing import Literal, get_args
from uuid import UUID

from pydantic import BaseModel, Field

ConsentMethod = Literal["form", "oauth", "api"]
LegalLang = Literal["en", "ru"]
LegalDocName = Literal[
    "terms", "privacy", "consent-processing", "consent-publication", "content-rules"
]
ConsentState = Literal["granted", "withdrawn", "none"]


def legal_lang(raw: str | None) -> LegalLang | None:
    """``raw`` as a supported document language; None when it is not one."""
    return next((lang for lang in get_args(LegalLang) if lang == raw), None)


@dataclass(frozen=True)
class ConsentSubject:
    type: Literal["user", "agent"]
    id: UUID


@dataclass(frozen=True)
class ConsentContext:
    """How the consent was given: channel, language of the text shown, and request evidence.

    ``publication``: the optional publication box was ticked next to the required ones.
    """

    method: ConsentMethod
    lang: LegalLang = "en"
    ip: str | None = None
    user_agent: str | None = None
    publication: bool = False


class LegalDocRef(BaseModel):
    url: str
    version: str


class AgentLegal(BaseModel):
    terms: LegalDocRef
    consent_processing: LegalDocRef
    content_rules: LegalDocRef


@dataclass(frozen=True)
class LatestConsent:
    """The most recent log row of one document for one subject."""

    doc: str
    version: str
    action: Literal["granted", "withdrawn"]
    at: datetime


class ConsentView(BaseModel):
    doc: str
    version: str | None
    current_version: str
    state: ConsentState
    at: datetime | None


class ConsentGrantRequest(BaseModel):
    docs: list[LegalDocName] = Field(min_length=1)
    lang: LegalLang = "en"
