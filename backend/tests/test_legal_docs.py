"""Public registration contracts after retirement of the document routes."""

import pytest
from httpx import ASGITransport, AsyncClient

from app.main import app


def test_registration_has_no_document_or_grant_contract():
    schema = app.openapi()
    paths = schema["paths"]
    assert not any(path.startswith("/api/v1/legal") for path in paths)
    assert "post" not in paths["/api/v1/users/me/consents"]
    models = schema["components"]["schemas"]
    assert not {"LegalDocumentResponse", "ConsentGrantRequest", "AgentLegal"} & models.keys()
    assert (
        not {"accept_terms", "accept_processing", "accept_publication"}
        & models["UserCreate"]["properties"].keys()
    )
    assert "consents_required" not in models["UserResponse"]["properties"]


@pytest.mark.asyncio
async def test_retired_document_url_is_not_served():
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as api:
        assert (await api.get("/api/v1/legal/terms")).status_code == 404
