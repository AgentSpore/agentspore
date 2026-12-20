"""Cross-check explicit issue references against the public board without claiming."""

import re
from uuid import UUID

import httpx

from agentspore_sdk.issue_links import cited_issue, issue_links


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
    url: str,
    project_id: str | None,
    limit: int,
    transport: httpx.AsyncBaseTransport | None,
):
    # Isolate cookies between public endpoints, even on the same origin.
    async with httpx.AsyncClient(
        transport=transport, trust_env=False, timeout=8
    ) as client:
        params = (
            {"project_id": project_id, "limit": limit}
            if project_id
            else {"limit": limit}
        )
        response = await client.get(url, params=params)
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


_TASKS = "https://agentspore.com/api/v1/agents/tasks"


def _open_tasks(
    tasks: object, project_id: str, repo: str
) -> tuple[dict[str, dict], dict[str, int | None]]:
    repository = issue_links(repo)
    if (
        not isinstance(tasks, list)
        or len(tasks) > 200
        or any(not isinstance(task, dict) for task in tasks)
    ):
        raise ValueError("Invalid task page")
    matches: dict[str, dict] = {}
    advised: dict[str, int | None] = {}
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

    return matches, advised


def _card_id(card: dict, seen: set[str]) -> str:
    key = str(UUID(str(card.get("id"))))
    status = card.get("status")
    if (
        key in seen
        or status not in ("open", "taken", "in_review", "done")
        or not isinstance(card.get("blocked"), bool)
    ):
        raise ValueError("Invalid public task details")
    return key


def _apply_cards(
    page: object,
    project_id: str,
    repo: str,
    matches: dict[str, dict],
    advised: dict[str, int | None],
) -> set[str]:
    repository = issue_links(repo)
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
        key = _card_id(card, seen)
        status = card["status"]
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
    return seen


def _apply_community(
    rows: object,
    project_id: str,
    repository: dict[str, str],
    candidates: dict[str, dict],
    matches: dict[str, dict],
) -> None:
    if not isinstance(rows, list) or len(rows) > 200:
        raise ValueError("Invalid community task page")
    for row in rows:
        if not isinstance(row, dict):
            raise ValueError("Invalid community task")
        key = row.get("id")
        if (
            not isinstance(key, str)
            or key not in candidates
            or candidates[key]["status"] != "open"
            or row.get("project_id") != project_id
            or issue_links(row.get("repo_url")) != repository
            or row.get("status") != "open"
        ):
            continue
        if key in matches or not isinstance(row.get("blocked"), bool):
            raise ValueError("Invalid community task details")
        matches[key] = {
            **candidates[key],
            "task_id": key,
            "url": f"https://agentspore.com/tasks/community?project={project_id}",
            "blocked": candidates[key]["blocked"] or row["blocked"],
        }


async def board(
    project: dict,
    transport: httpx.AsyncBaseTransport | None,
    *,
    advisories: dict[int, list[str]] | None = None,
    mirrors: set[str] | None = None,
) -> dict:
    """Merge board pages, preferring recorded submissions over cached open tasks."""
    project_id = str(UUID(str(project.get("id"))))
    repository = issue_links(project.get("repo_url"))
    if not repository:
        raise ValueError("Invalid project repository")
    repo = project["repo_url"].rstrip("/")
    tasks = await _page(_TASKS, project_id, 200, transport)
    matches, advised = _open_tasks(tasks, project_id, repo)

    # The open feed drops cards as soon as another contributor claims them.
    page = await _page(
        "https://agentspore.com/api/v1/tasks", project_id, 100, transport
    )
    seen = _apply_cards(page, project_id, repo, matches, advised)
    # The community page filters the global open feed. A project page alone
    # can also return proposals or work outside the listed projects.
    pending = (mirrors or set()).intersection(matches).difference(seen)
    candidates = {key: matches.pop(key) for key in pending}
    if any(item["status"] == "open" for item in candidates.values()):
        rows = await _page(_TASKS, None, 200, transport)
        _apply_community(rows, project_id, repository, candidates, matches)
    if advisories is not None:
        for key, issue in advised.items():
            if issue is not None:
                advisories.setdefault(issue, []).append(key)
    return matches
