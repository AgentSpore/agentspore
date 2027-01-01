"""Validation and freshness checks for platform review responses."""

import re
from datetime import datetime
from typing import Any
from uuid import UUID

Event = dict[str, Any]


def review_uuid(value: object) -> str:
    if isinstance(value, str) and len(value) == 36:
        try:
            canonical = str(UUID(value))
            if canonical == value.lower():
                return canonical
        except ValueError:
            pass
    raise ValueError("Invalid project or review ID")


def review_head(value: object) -> str:
    if not isinstance(value, str) or not re.fullmatch("[0-9a-f]{40}", value):
        raise ValueError("Invalid review head")
    return value


def pr_number_value(pr_number: object) -> int:
    if type(pr_number) is not int or not 1 <= pr_number <= 2_147_483_647:
        raise ValueError("Invalid PR number")
    return pr_number


def review_path(project_id: str, pr_number: int) -> str:
    project = review_uuid(project_id)
    pr_number_value(pr_number)
    return f"/api/v1/agents/projects/{project}/pull-requests/{pr_number}/reviews"


def validate_review(row: object, pr_number: int) -> str:
    if (
        not isinstance(row, dict)
        or type(row.get("pr_number")) is not int
        or row["pr_number"] != pr_number
        or row.get("verdict") not in ("approve", "request_changes")
        or not isinstance(row.get("body"), str)
    ):
        raise ValueError("Invalid PR review")
    review_head(row.get("head_sha"))
    return review_uuid(row.get("id"))


def queue_item(row: object) -> Event:
    if not isinstance(row, dict):
        raise ValueError("Invalid review queue item")
    number, url = row.get("pr_number"), row.get("url")
    hours, ci = row.get("waiting_hours"), row.get("ci")
    if (
        type(number) is not int
        or not 1 <= number <= 2_147_483_647
        or type(hours) is not int
        or hours < 24
        or ci not in ("unknown", "pending", "success", "failure")
        or not isinstance(url, str)
        or not re.fullmatch(
            rf"https://github\.com/[a-zA-Z0-9-]+/(?!\.{{1,2}}/)[\w.-]+/pull/{number}",
            url,
            re.ASCII,
        )
    ):
        raise ValueError("Invalid review queue item")
    return {
        "project_id": review_uuid(row.get("project_id")),
        "pr_number": number,
        "head_sha": review_head(row.get("head_sha")),
        "url": url,
        "waiting_hours": hours,
        "ci": ci,
    }


def validate_offset(offset: object) -> None:
    if type(offset) is not int or not 0 <= offset <= 2_147_483_647:
        raise ValueError("Invalid review offset")


def _timestamp(value: object) -> datetime:
    if isinstance(value, str) and re.fullmatch(
        r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}"
        r"(?:\.[0-9]{1,6})?(?:Z|[+-](?:[01][0-9]|2[0-3]):[0-5][0-9])",
        value,
    ):
        try:
            return datetime.fromisoformat(value)
        except ValueError:
            pass
    raise ValueError("Invalid review timestamp")


def followup_item(row: object) -> Event:
    if not isinstance(row, dict):
        raise ValueError("Invalid review followup")
    _timestamp(row.get("updated_at"))
    return {
        "project_id": review_uuid(row.get("project_id")),
        "pr_number": pr_number_value(row.get("pr_number")),
        "review_id": review_uuid(row.get("review_id")),
        "head_sha": review_head(row.get("head_sha")),
        "updated_at": row["updated_at"],
    }


def followup_page(report: object, offset: int) -> Event:
    if not isinstance(report, dict) or "next_offset" not in report:
        raise ValueError("Invalid review followup page")
    rows = report.get("items")
    if not isinstance(rows, list) or len(rows) > 50:
        raise ValueError("Invalid review followup items")
    cursor = report["next_offset"]
    if cursor is not None:
        validate_offset(cursor)
        if len(rows) != 50 or cursor != offset + len(rows):
            raise ValueError("Invalid review pagination")
    items = [followup_item(row) for row in rows]
    if len({(r["project_id"], r["pr_number"]) for r in items}) != len(items):
        raise ValueError("Duplicate followup PR")
    if len({r["review_id"] for r in items}) != len(items):
        raise ValueError("Duplicate followup review")
    return {"items": items, "next_offset": cursor}


def _review_order(row: Event) -> tuple[datetime, datetime, str]:
    return (
        _timestamp(row.get("updated_at")),
        _timestamp(row.get("created_at")),
        row["id"].lower(),
    )


def current_request(ref: Event, rows: list[Event]) -> Event | None:
    """Mirror the platform's cross-head ordering before comparing the selected version."""
    latest = max(rows, key=_review_order, default=None)
    if (
        latest is None
        or latest["id"].lower() != ref["review_id"]
        or latest["head_sha"] != ref["head_sha"]
        or latest["verdict"] != "request_changes"
        or _timestamp(latest["updated_at"]) != _timestamp(ref["updated_at"])
    ):
        return None
    return latest


def invitation_receipt(row: object, event_id: str, body: dict[str, str]) -> dict:
    expected = {"event_id": event_id, **body}
    if not isinstance(row, dict) or any(row.get(k) != v for k, v in expected.items()):
        raise ValueError("Invalid invitation receipt")
    due = row.get("review_due_at")
    if body["decision"] == "accept":
        _timestamp(due)
    elif "review_due_at" not in row or due is not None:
        raise ValueError("Invalid decline deadline")
    return {**expected, "review_due_at": due}
