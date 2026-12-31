"""Contract checks use synthetic Persona responses only."""

import json
from uuid import uuid4

import httpx
import pytest
from pydantic import SecretStr

from app.core.config import get_settings
from app.services.persona_sandbox import PersonaSandbox


def configure(monkeypatch, binding):
    settings = get_settings()
    for key, value in dict(
        key=SecretStr("persona_sandbox_synthetic"),
        environment="env_test",
        organization="org_test",
        inquiry="inq_test",
        template="itmpl_test",
        version="itmplv_test",
    ).items():
        monkeypatch.setattr(settings, "persona_sandbox_" + key, value)
    headers = {"Persona-Environment-Id": "env_test", "Persona-Organization-Id": "org_test"}
    data = dict(
        type="inquiry",
        id="inq_test",
        attributes={"reference-id": str(binding), "status": "approved"},
        relationships={
            key: dict(data=dict(type=key, id=value))
            for key, value in (
                ("inquiry-template", "itmpl_test"),
                ("inquiry-template-version", "itmplv_test"),
            )
        },
    )
    return headers, data


@pytest.mark.parametrize(
    "case",
    [
        "valid",
        "wrong_binding",
        "wrong_org",
        "wrong_env",
        "expired",
        "completed",
        "wrong_version",
        "wrong_template",
        "wrong_inquiry",
        "duplicate",
        "bad_json",
        "redirect",
        "timeout",
        "too_large",
        "limited",
        "production",
        "missing",
        "malformed",
    ],
)
async def test_contract(monkeypatch, case):
    binding = uuid4()
    headers, data = configure(monkeypatch, binding)
    if case == "wrong_binding":
        data["attributes"]["reference-id"] = str(uuid4())
    if case == "wrong_env":
        headers.clear()
    if case == "wrong_org":
        headers["Persona-Organization-Id"] = "org_other"
    if case in {"expired", "completed"}:
        data["attributes"]["status"] = case
    if case == "wrong_template":
        data["relationships"].pop("inquiry-template")
    if case == "wrong_version":
        data["relationships"]["inquiry-template-version"]["data"]["id"] = "itmplv_old"
    if case == "wrong_inquiry":
        data["id"] = "inq_other"
    if case in {"production", "missing"}:
        monkeypatch.setattr(
            get_settings(),
            "persona_sandbox_key",
            None if case == "missing" else SecretStr("persona_production_synthetic"),
        )

    def respond(request):
        assert case not in {"production", "missing"}
        assert request.method == "GET"
        assert str(request.url) == "https://api.withpersona.com/api/v1/inquiries/inq_test"
        assert request.headers["Persona-Version"] == "2025-10-27"
        if case == "timeout":
            raise httpx.ReadTimeout("synthetic")
        if case == "redirect":
            return httpx.Response(302, headers={"Location": "https://example.invalid"})
        if case == "limited":
            return httpx.Response(429)
        if case == "duplicate":
            body = json.dumps({"data": data}).replace('"status":', '"status":"declined","status":')
            return httpx.Response(200, headers=headers, content=body)
        if case == "bad_json":
            return httpx.Response(200, headers=headers, content=b"not json")
        if case == "too_large":
            data["unused"] = "x" * 600000
        return httpx.Response(
            200, headers=headers, json={"data": data if case != "malformed" else []}
        )

    assert await PersonaSandbox(httpx.MockTransport(respond)).approved(binding) is (case == "valid")


def simulate(monkeypatch, binding):
    headers, data = configure(monkeypatch, binding)

    def respond(request):
        return httpx.Response(200, headers=headers, json={"data": data})

    monkeypatch.setattr(httpx, "AsyncHTTPTransport", lambda **kwargs: httpx.MockTransport(respond))
    return data
