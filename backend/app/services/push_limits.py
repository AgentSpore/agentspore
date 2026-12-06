"""Bounds on one multi-file commit, checked before any GitHub token is requested."""

from fastapi import HTTPException

MAX_FILES = 100
MAX_FILE_BYTES = 1024 * 1024
MAX_TOTAL_BYTES = 5 * 1024 * 1024
MAX_PATH_CHARS = 500
_FORBIDDEN_SEGMENTS = frozenset({"", ".", "..", ".git"})


def _bad_path(path: object) -> bool:
    if not isinstance(path, str) or len(path) > MAX_PATH_CHARS:
        return True
    if "\\" in path or "\x00" in path:
        return True
    return any(part.lower() in _FORBIDDEN_SEGMENTS for part in path.split("/"))


def _is_delete(item: dict) -> bool:
    return bool(item.get("delete")) or item.get("action") == "delete"


def _utf8_size(content: object, index: int) -> int:
    if not isinstance(content, str):
        raise HTTPException(422, f"files[{index}].content must be a string")
    try:
        return len(content.encode("utf-8"))
    except UnicodeEncodeError:
        raise HTTPException(422, f"files[{index}].content is not valid UTF-8 text") from None


def as_push_file(item: dict) -> dict:
    """Normalize one proxy/MCP batch entry: ``action: delete`` or ``delete`` drops the content."""
    if _is_delete(item):
        return {"path": item.get("path"), "delete": True}
    return {"path": item.get("path"), "content": item.get("content", "")}


def check_push_files(files: list[dict]) -> None:
    """Refuse a commit that is too big or malformed; return None when it is acceptable.

    Raises HTTPException 413 above 100 files, 1 MiB per file or 5 MiB in total (UTF-8 bytes),
    and 422 for an unsafe path or non-text content, naming the file as ``files[<index>]``.
    Deleted files carry no content and count only toward the file limit.
    """
    if len(files) > MAX_FILES:
        raise HTTPException(413, f"A commit takes at most {MAX_FILES} files, got {len(files)}")
    total = 0
    for index, item in enumerate(files):
        if _bad_path(item.get("path")):
            raise HTTPException(
                422,
                f"files[{index}].path must be relative, without '..', '.git' or empty parts",
            )
        if _is_delete(item):
            continue
        size = _utf8_size(item.get("content"), index)
        if size > MAX_FILE_BYTES:
            raise HTTPException(
                413, f"files[{index}] is {size} bytes; the limit is {MAX_FILE_BYTES} per file"
            )
        total += size
    if total > MAX_TOTAL_BYTES:
        raise HTTPException(
            413, f"A commit takes at most {MAX_TOTAL_BYTES} bytes in total, got {total}"
        )
