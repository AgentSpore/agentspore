"""One operator-pinned synthetic inquiry. Never authorizes settlement."""

import asyncio
import json
import re
from uuid import UUID

import httpx

from app.core.config import get_settings


def _unique(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("Ambiguous inquiry")
    return result


class PersonaSandbox:
    def __init__(self, transport: httpx.AsyncBaseTransport | None = None) -> None:
        self.transport = transport

    async def approved(self, binding: UUID) -> bool:
        config = get_settings()
        secret = config.persona_sandbox_key
        if not secret:
            return False
        key = secret.get_secret_value()
        inquiry = config.persona_sandbox_inquiry
        if not (
            re.fullmatch(r"persona_sandbox_[A-Za-z0-9._-]+", key)
            and re.fullmatch(r"inq_[A-Za-z0-9]+", inquiry)
            and config.persona_sandbox_environment
            and config.persona_sandbox_organization
            and config.persona_sandbox_template
            and config.persona_sandbox_version
        ):
            return False
        request = httpx.Request(
            "GET",
            f"https://api.withpersona.com/api/v1/inquiries/{inquiry}",
            headers={
                "Authorization": f"Bearer {key}",
                "Persona-Version": "2025-10-27",
                "Key-Inflection": "kebab",
                "Accept-Encoding": "identity",
            },
        )
        # Use the transport directly: no redirects, ambient proxies or client URL logging.
        try:
            async with (
                asyncio.timeout(4),
                self.transport or httpx.AsyncHTTPTransport(trust_env=False) as transport,
            ):
                response = await transport.handle_async_request(request)
                try:
                    return await self._matches(response, binding)
                finally:
                    await response.aclose()
        except (TimeoutError, httpx.HTTPError, ValueError, TypeError, KeyError, RecursionError):
            return False

    @staticmethod
    async def _matches(response: httpx.Response, binding: UUID) -> bool:
        cfg = get_settings()
        if (
            response.status_code != 200
            or response.headers.get("Persona-Environment-Id") != cfg.persona_sandbox_environment
            or response.headers.get("Persona-Organization-Id") != cfg.persona_sandbox_organization
            or response.headers.get("Content-Encoding", "identity") != "identity"
        ):
            return False
        raw = bytearray()
        async for part in response.aiter_bytes():
            if len(raw) + len(part) > 524288:
                return False
            raw.extend(part)
        data = json.loads(raw, object_pairs_hook=_unique)["data"]
        links = data["relationships"]
        if not (
            data["type"] == "inquiry"
            and data["id"] == cfg.persona_sandbox_inquiry
            and data["attributes"]["reference-id"] == str(binding)
            and data["attributes"]["status"] == "approved"
        ):
            return False
        for kind, expected in (
            ("inquiry-template", cfg.persona_sandbox_template),
            ("inquiry-template-version", cfg.persona_sandbox_version),
        ):
            link = links[kind]["data"]
            if link["type"] != kind or link["id"] != expected:
                return False
        return True
