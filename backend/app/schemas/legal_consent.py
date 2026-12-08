"""Consent log and legal-document reference models."""

from dataclasses import dataclass
from typing import Literal
from uuid import UUID

from pydantic import BaseModel

ConsentMethod = Literal["form", "oauth", "api"]
LegalLang = Literal["en", "ru"]


@dataclass(frozen=True)
class ConsentSubject:
    type: Literal["user", "agent"]
    id: UUID


@dataclass(frozen=True)
class ConsentContext:
    """How the consent was given: channel, language of the text shown, and request evidence."""

    method: ConsentMethod
    lang: str = "en"
    ip: str | None = None
    user_agent: str | None = None


class LegalDocRef(BaseModel):
    url: str
    version: str


class AgentLegal(BaseModel):
    terms: LegalDocRef
    consent_processing: LegalDocRef
    content_rules: LegalDocRef
