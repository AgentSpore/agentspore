"""Cross-check explicit issue references against the public board without claiming."""

import re
from uuid import UUID

import httpx

from agentspore_sdk.issue_links import cited_issue, issue_links

# Recognize the outreach template. Never use a Markdown destination as a request URL.
_REFERENCE = re.compile(
    r"\]\(https://agentspore\.com/tasks\?detail=([0-9a-f-]{36})(?:&utm_source=github)?\)"
)


def references(body: str | None) -> list[str]:
    return list(dict.fromkeys(_REFERENCE.findall(body or "")))


def _advised_issue(description: object, repo: str, number: int | None) -> int | None:
    if not isinstance(description, str):
        return None
    match = re.match(
        rf"Before claiming, check {re.escape(repo)}/pull/([1-9][0-9]{{0,9}})"
        rf" for issue #([1-9][0-9]{{0,9}})[.](?:\s|$)",
        description,
        re.ASCII | re.IGNORECASE,
    )
    if not match:
        # Only non-open public cards use this path without an advisory PR number.
        return cited_issue(description, repo) if number is None else None
    if int(match[1]) > 2147483647:
        return None
    if number is not None and int(match[1]) != number:
        return None
    return int(match[2])


async def _page(
    url: str, project_id: str, limit: int, transport: httpx.AsyncBaseTransport | None
):
    # Isolate cookies between public endpoints, even on the same origin.
    async with httpx.AsyncClient(
        transport=transport, trust_env=False, timeout=8
    ) as client:
        response = await client.get(
            url, params={"project_id": project_id, "limit": limit}
        )
        return response.raise_for_status().json()


def _submission_number(pr: object, repo: str) -> int | None:
    if pr is None:
        return None
    if isinstance(pr, dict):
        number = pr.get("number")
        if (
            type(number) is int
            and 0 < number <= 2147483647
            and pr.get("url") == f"{repo}/pull/{number}"
        ):
            return number
    raise ValueError("Invalid task pull request")


async def board(
    project: dict,
    transport: httpx.AsyncBaseTransport | None,
    *,
    advisories: dict[int, list[str]] | None = None,
) -> dict:
    project_id = str(UUID(str(project.get("id"))))
    repository = issue_links(project.get("repo_url"))
    if not repository:
        raise ValueError("Invalid project repository")
    tasks = await _page(
        "https://agentspore.com/api/v1/agents/tasks", project_id, 200, transport
    )
    if (
        not isinstance(tasks, list)
        or len(tasks) > 200
        or any(not isinstance(task, dict) for task in tasks)
    ):
        raise ValueError("Invalid task page")
    matches = {}
    advised = {}
    repo = project["repo_url"].rstrip("/")
    for task in tasks:
        if (
            task.get("project_id") != project_id
            or issue_links(task.get("repo_url")) != repository
        ):
            continue
        key = str(UUID(str(task.get("id"))))
        if (
            not isinstance(task.get("status"), str)
            or not isinstance(task.get("blocked"), bool)
            or key in matches
        ):
            raise ValueError("Invalid task details")
        matches[key] = {
            "url": f"https://agentspore.com/tasks?detail={key}",
            "status": task["status"],
            "blocked": task["blocked"],
        }
        number = task.get("check_pr_number")
        if type(number) is int and 0 < number <= 2147483647:
            matches[key]["check_pr_number"] = number
            advised[key] = _advised_issue(task.get("description"), repo, number)

    # The open feed drops cards as soon as another contributor claims them.
    page = await _page(
        "https://agentspore.com/api/v1/tasks", project_id, 100, transport
    )
    cards = page.get("items") if isinstance(page, dict) else None
    if not isinstance(cards, list) or len(cards) > 100:
        raise ValueError("Invalid public task page")
    seen = set()
    for card in cards:
        if not isinstance(card, dict) or not isinstance(card.get("project"), dict):
            raise ValueError("Invalid public task")
        owner = card["project"]
        if (
            owner.get("id") != project_id
            or issue_links(owner.get("repo_url")) != repository
        ):
            continue
        key = str(UUID(str(card.get("id"))))
        status = card.get("status")
        if (
            key in seen
            or status not in ("open", "taken", "in_review", "done")
            or not isinstance(card.get("blocked"), bool)
        ):
            raise ValueError("Invalid public task details")
        seen.add(key)
        if status == "open":
            continue
        # Prefer a non-open state if the two cached feeds disagree.
        matches[key] = {
            "url": f"https://agentspore.com/tasks?detail={key}",
            "status": status,
            "blocked": card["blocked"],
        }
        number = _submission_number(card.get("pull_request"), repo)
        if number is not None:
            matches[key]["check_pr_number"] = number
        # The advisory identifies the issue. Its PR may predate the submission.
        advised[key] = _advised_issue(card.get("description"), repo, None)
    if advisories is not None:
        for key, issue in advised.items():
            if issue is not None:
                advisories.setdefault(issue, []).append(key)
    return matches
