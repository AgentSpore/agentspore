"""Client IP of an ASGI request, honouring X-Forwarded-For only from trusted proxies."""

import ipaddress

from starlette.datastructures import Headers
from starlette.types import Scope

from app.core.config import get_settings


def _is_trusted(host: str) -> bool:
    try:
        addr = ipaddress.ip_address(host)
    except ValueError:
        return False
    for entry in get_settings().trusted_proxy_ips:
        try:
            if addr in ipaddress.ip_network(entry, strict=False):
                return True
        except ValueError:
            continue
    return False


def client_ip(scope: Scope) -> str:
    """Same answer as `app.api.deps.client_ip` (TRUSTED_PROXY_IPS), computed from the scope.

    A copy only because that module cannot be imported from here without an import cycle
    (app.api.v1.mcp_card -> remote_mcp.server -> remote_mcp.auth); a parity test keeps them equal.
    """
    client = scope.get("client")
    if not client:
        return "unknown"
    host = client[0]
    if _is_trusted(host):
        forwarded = Headers(scope=scope).get("x-forwarded-for", "")
        if forwarded:
            return forwarded.split(",")[0].strip()
    return host
