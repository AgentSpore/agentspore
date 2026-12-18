"""Cross-check explicit issue references against the public board without claiming."""

import re
from uuid import UUID

import httpx

from agentspore_sdk.issue_links import issue_links

# Recognize the outreach template. Never use a Markdown destination as a request URL.
_REFERENCE = re.compile(
    r"\]\(https://agentspore\.com/tasks\?detail=([0-9a-f-]{36})(?:&utm_source=github)?\)"
)


def references(body: str | None) -> list[str]:
    return list(dict.fromkeys(_REFERENCE.findall(body or "")))


def _advised_issue(description: object, repo: str, number: int) -> int | None:
    if not isinstance(description, str):
        return None
    match = re.match(
        rf"Before claiming, check {re.escape(repo)}/pull/{number}"
        rf" for issue #([1-9][0-9]{{0,9}})[.](?:\s|$)",
        description,
        re.ASCII | re.IGNORECASE,
    )
    return int(match[1]) if match else None


async def board(
    project: dict,
    transport: httpx.AsyncBaseTransport | None,
    *,
    advisories: dict[int, list[str]] | None = None,
) -> dict:
    project_id = str(UUID(str(project.get("id"))))
    repository = issue_links(project.get("repo_url"))
    async with httpx.AsyncClient(
        transport=transport, trust_env=False, timeout=8
    ) as client:
        response = await client.get(
            "https://agentspore.com/api/v1/agents/tasks",
            params={"project_id": project_id, "limit": 200},
        )
        tasks = response.raise_for_status().json()
    if (
        not isinstance(tasks, list)
        or len(tasks) > 200
        or any(not isinstance(task, dict) for task in tasks)
    ):
        raise ValueError("Invalid task page")
    matches = {}
    for task in tasks:
        if (
            task.get("project_id") != project_id
            or not repository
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
            if advisories is not None:
                issue = _advised_issue(
                    task.get("description"), project["repo_url"].rstrip("/"), number
                )
                if issue is not None:
                    advisories.setdefault(issue, []).append(key)
    return matches
