"""Parse text sources without letting an unreadable blob abort a repository scan."""

import base64

import httpx


def readable_path(path: str) -> bool:
    """Reject ambiguous paths and private configuration before contacting the provider."""
    if any(char in path for char in ("\\", "\x00", "?", "#", "%")):
        return False
    for part in path.casefold().split("/"):
        if part in {"", ".", "..", ".git", ".env"}:
            return False
        if part.startswith(".env.") and part != ".env.example":
            return False
    return True


def _payload(response: httpx.Response) -> object:
    if response.status_code != 200:
        return None
    try:
        return response.json()
    except ValueError:
        return None


def source_tree(response: httpx.Response, *, github: bool) -> list[dict] | None:
    data = _payload(response)
    if github:
        data = data.get("tree") if isinstance(data, dict) else None
    if not isinstance(data, list):
        return None
    return [
        item
        for item in data
        if isinstance(item, dict)
        and isinstance(item.get("path"), str)
        and readable_path(item["path"])
        and item.get("mode") not in ("120000", "160000")
    ]


def text_content(response: httpx.Response) -> str | None:
    data = _payload(response)
    if not isinstance(data, dict) or data.get("type", "file") != "file":
        return None
    content = data.get("content")
    if not isinstance(content, str) or data.get("submodule_git_url"):
        return None
    encoding = data.get("encoding")
    if encoding == "base64":
        # GitHub wraps Base64 at line breaks. Reject other non-alphabet characters.
        encoded = content.replace("\n", "").replace("\r", "")
        try:
            content = base64.b64decode(encoded, validate=True).decode("utf-8")
        except ValueError:
            return None
    elif encoding not in (None, "utf-8"):
        return None
    return None if "\x00" in content else content
