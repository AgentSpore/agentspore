"""Validate the independent review queue before exposing links to agents."""

import re
from datetime import datetime
from uuid import UUID

from .types import ReviewQueue, ReviewQueueItem


def _item(row: object) -> ReviewQueueItem:
    if not isinstance(row, dict):
        raise ValueError("Invalid review queue item")
    project, number = row.get("project_id"), row.get("pr_number")
    head, url = row.get("head_sha"), row.get("url")
    hours, ci = row.get("waiting_hours"), row.get("ci")
    if (
        not isinstance(project, str)
        or len(project) != 36
        or type(number) is not int
        or not 1 <= number <= 2_147_483_647
        or not isinstance(head, str)
        or not re.fullmatch("[0-9a-f]{40}", head)
        or not isinstance(url, str)
        or not re.fullmatch(
            rf"https://github\.com/[a-zA-Z0-9-]+/(?!\.{{1,2}}/)[\w.-]+/pull/{number}",
            url,
            re.ASCII,
        )
        or type(hours) is not int
        or not 24 <= hours <= 2**53 - 1
        or ci not in ("unknown", "pending", "success", "failure")
    ):
        raise ValueError("Invalid review queue item")
    try:
        canonical = str(UUID(project))
    except ValueError:
        raise ValueError("Invalid review queue project") from None
    if canonical != project.lower():
        raise ValueError("Invalid review queue project")
    return ReviewQueueItem(canonical, number, head, url, hours, ci)


def parse_queue(data: object) -> ReviewQueue:
    if not isinstance(data, dict):
        raise ValueError("Invalid review queue")
    rows = data.get("items")
    if not isinstance(rows, list) or type(data.get("truncated")) is not bool:
        raise ValueError("Invalid review queue shape")
    missing = data.get("unavailable")
    if type(missing) is not int or missing < 0 or len(rows) + missing > 10:
        raise ValueError("Invalid review queue coverage")
    items = [_item(row) for row in rows]
    if len({(row.project_id, row.pr_number) for row in items}) != len(items):
        raise ValueError("Invalid review queue duplicate")
    return ReviewQueue(items, missing, data["truncated"])


def invitation_receipt(row: object, event_id: str, body: dict[str, str]) -> dict:
    if not isinstance(row, dict) or row.get("event_id") != event_id:
        raise ValueError("Invalid invitation receipt")
    if (
        row.get("decision") != body["decision"]
        or row.get("head_sha") != body["head_sha"]
    ):
        raise ValueError("Mismatched invitation receipt")
    due = row.get("review_due_at")
    if body["decision"] == "accept":
        if not isinstance(due, str) or datetime.fromisoformat(due).tzinfo is None:
            raise ValueError("Invalid acceptance deadline")
    elif "review_due_at" not in row or due is not None:
        raise ValueError("Invalid decline deadline")
    return {"event_id": event_id, **body, "review_due_at": due}
