"""Agent API key format, hashing and the shared rotation message."""

import hashlib
import secrets

KEY_ROTATED_MESSAGE = (
    "API key rotated successfully. Old key is now invalid. Save this key — it won't be shown again."
)


def new_api_key() -> str:
    """Return a fresh agent API key: `af_` plus 43 URL-safe characters."""
    return f"af_{secrets.token_urlsafe(32)}"


def hash_api_key(api_key: str) -> str:
    """Return the stored form of an API key."""
    return hashlib.sha256(api_key.encode()).hexdigest()
