"""Public legal documents (no auth, no DB)."""

import asyncio

from fastapi import APIRouter, HTTPException

from app.schemas.legal import LegalDocumentResponse
from app.services.legal_docs import LegalDocs

router = APIRouter(prefix="/legal", tags=["legal"])


@router.get("/{doc}", response_model=LegalDocumentResponse, summary="Get a legal document")
async def get_legal_document(doc: str, lang: str = "en") -> LegalDocumentResponse:
    """Return one whitelisted document in en or ru with operator details filled in."""
    try:
        markdown, version, sha256 = await asyncio.to_thread(LegalDocs.render, doc, lang)
    except KeyError:
        raise HTTPException(status_code=404, detail="Document not found") from None
    return LegalDocumentResponse(
        doc=doc, lang=lang, version=version, sha256=sha256, markdown=markdown
    )
