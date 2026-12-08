from pydantic import BaseModel


class LegalDocumentResponse(BaseModel):
    doc: str
    lang: str
    version: str
    sha256: str
    markdown: str
