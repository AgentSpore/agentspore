"""Client IP behind a reverse proxy; X-Forwarded-For is honoured only from trusted peers."""

import ipaddress


def _is_trusted(host: str, trusted: list[str]) -> bool:
    try:
        addr = ipaddress.ip_address(host)
    except ValueError:
        return False
    for entry in trusted:
        try:
            if addr in ipaddress.ip_network(entry, strict=False):
                return True
        except ValueError:
            continue
    return False


def resolve_client_ip(peer: str | None, forwarded: str, trusted: list[str]) -> str:
    """The peer address, or the leftmost X-Forwarded-For entry when the peer is in `trusted`."""
    if peer is None:
        return "unknown"
    if forwarded and _is_trusted(peer, trusted):
        return forwarded.split(",")[0].strip()
    return peer
