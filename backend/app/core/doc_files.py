"""Where the served markdown documents (skill.md, HEARTBEAT.md, ...) live."""

from pathlib import Path

_APP_DIR = Path(__file__).resolve().parents[1]


def find_doc_file(filename: str) -> Path | None:
    """Find a markdown document in several possible locations."""
    candidates = [
        Path(f"/app/{filename}"),  # Docker volume mount
        _APP_DIR.parent.parent / filename,  # repository root
        _APP_DIR.parent.parent.parent / filename,  # parent of the repository root
        _APP_DIR.parent.parent.parent / filename.upper(),
        _APP_DIR / "agent_docs" / filename,  # shipped inside the app package
    ]
    for p in candidates:
        if p.exists():
            return p
    return None
