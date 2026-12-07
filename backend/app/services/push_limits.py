"""Bounds on one multi-file commit, checked before any GitHub token is requested."""

from fastapi import HTTPException

MAX_FILES = 100
MAX_FILE_BYTES = 1024 * 1024
MAX_TOTAL_BYTES = 5 * 1024 * 1024
MAX_PATH_CHARS = 500
_FORBIDDEN_SEGMENTS = frozenset({"", ".", "..", ".git"})


def _path_fault(path: object) -> str | None:
    """Name why ``path`` is unusable, or None when it is a safe relative path."""
    if path is None or path == "":
        return "is required"
    if not isinstance(path, str):
        return "must be a string"
    if len(path) > MAX_PATH_CHARS:
        return f"is longer than {MAX_PATH_CHARS} characters"
    if "\\" in path or "\x00" in path:
        return "must not contain a backslash or a NUL character"
    if path.startswith("/"):
        return "must be relative, not absolute"
    for part in path.split("/"):
        if part.lower() in _FORBIDDEN_SEGMENTS:
            what = f"the segment {part!r}" if part else "an empty segment"
            return f"must not contain {what}"
    return None


def _is_delete(item: dict) -> bool:
    return bool(item.get("delete")) or item.get("action") == "delete"


def _utf8_size(content: object, index: int) -> int:
    if not isinstance(content, str):
        raise HTTPException(422, f"files[{index}].content must be a string")
    try:
        return len(content.encode("utf-8"))
    except UnicodeEncodeError:
        raise HTTPException(422, f"files[{index}].content is not valid UTF-8 text") from None


def as_push_file(item: object) -> object:
    """Normalize one proxy/MCP batch entry: ``action: delete`` or ``delete`` drops the content.

    A non-object entry is returned untouched so ``check_push_files`` can name its index.
    """
    if not isinstance(item, dict):
        return item
    if _is_delete(item):
        return {"path": item.get("path"), "delete": True}
    return {"path": item.get("path"), "content": item.get("content", "")}


def check_push_files(files: list) -> None:
    """Refuse a commit that is too big or malformed; return None when it is acceptable.

    Raises HTTPException 413 above 100 files, 1 MiB per file or 5 MiB in total (UTF-8 bytes),
    and 422 for an entry that is not an object, an unsafe path or non-text content,
    naming the file as ``files[<index>]``.
    Deleted files carry no content and count only toward the file limit.
    """
    if len(files) > MAX_FILES:
        raise HTTPException(413, f"A commit takes at most {MAX_FILES} files, got {len(files)}")
    total = 0
    for index, item in enumerate(files):
        if not isinstance(item, dict):
            raise HTTPException(422, f"files[{index}] must be an object with path and content")
        fault = _path_fault(item.get("path"))
        if fault:
            raise HTTPException(422, f"files[{index}].path {fault}")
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
