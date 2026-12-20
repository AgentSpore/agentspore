"""Find AgentSpore projects and preview open issues without credentials."""

import argparse
import asyncio
import json

import httpx

from agentspore_sdk.issue_links import issue_links
from agentspore_sdk.issue_tasks import board, mirror_id, references


_CONTRIBUTING = ("active", "building", "deployed", "submitted")
_CATALOG_LIMIT = 500


async def _catalog(transport: httpx.AsyncBaseTransport | None) -> list[dict]:
    async with httpx.AsyncClient(
        transport=transport, trust_env=False, timeout=8
    ) as client:
        response = await client.get(
            f"https://agentspore.com/api/v1/agents/projects?limit={_CATALOG_LIMIT}"
        )
        projects = response.raise_for_status().json()
    if not isinstance(projects, list) or len(projects) > _CATALOG_LIMIT:
        raise ValueError("Invalid catalog")
    if any(not isinstance(project, dict) for project in projects):
        raise ValueError("Invalid project")
    return projects


async def list_projects(transport: httpx.AsyncBaseTransport | None = None) -> dict:
    """List official repository slugs without implying that issues are available."""
    projects = await _catalog(transport)
    eligible: dict[str, str] = {}
    for project in projects:
        repo, status = project.get("repo_url"), project.get("status")
        if status in _CONTRIBUTING and isinstance(repo, str) and issue_links(repo):
            slug = repo.rstrip("/").split("/")[-1].lower()
            eligible.setdefault(slug, status)
    return {
        "limit_reached": len(projects) == _CATALOG_LIMIT,
        "projects": [
            {"slug": slug, "status": eligible[slug]} for slug in sorted(eligible)
        ],
    }


async def _fetch_issues(
    slug: str, transport: httpx.AsyncBaseTransport | None
) -> tuple[dict, dict[str, str], list[dict], bool]:
    for project in await _catalog(transport):
        repo = project.get("repo_url")
        links = issue_links(repo)
        if (
            isinstance(repo, str)
            and links
            and repo.rstrip("/").split("/")[-1].lower() == slug.lower()
        ):
            break
    else:
        raise ValueError("Repository missing from catalog page")

    async with httpx.AsyncClient(
        transport=transport, trust_env=False, timeout=8
    ) as client:
        response = await client.get(links["issues_api_url"])
        rows = response.raise_for_status().json()
    if not isinstance(rows, list) or len(rows) > 100:
        raise ValueError("Invalid GitHub page")
    return project, links, rows, "next" in response.links


def _is_open_issue(row: dict) -> bool:
    if not isinstance(row, dict):
        raise ValueError("Invalid GitHub item")
    if "pull_request" in row or row.get("state") == "closed":
        return False
    number = row.get("number")
    comments = row.get("comments")
    if (
        row.get("state") != "open"
        or type(number) is not int
        or number < 1
        or type(comments) is not int
        or comments < 0
        or not isinstance(row.get("title"), str)
        or not isinstance(row.get("assignees"), list)
    ):
        raise ValueError("Invalid issue")
    return True


def _needs_help(row: dict) -> bool:
    if row["assignees"]:
        return False
    labels = row.get("labels")
    if not isinstance(labels, list) or any(
        not isinstance(label, dict) or not isinstance(label.get("name"), str)
        for label in labels
    ):
        raise ValueError("Invalid issue labels")
    return any(label["name"].casefold() == "help wanted" for label in labels)


async def discover(
    slug: str,
    transport: httpx.AsyncBaseTransport | None = None,
    *,
    help_wanted: bool = False,
    check_tasks: bool = False,
) -> dict:
    """Read one catalog page and at most one GitHub page, using isolated clients."""
    project, links, rows, more_pages = await _fetch_issues(slug, transport)
    issues = []
    task_ids = []
    mirrors = set()
    for row in rows:
        if not _is_open_issue(row) or (help_wanted and not _needs_help(row)):
            continue
        number = row["number"]
        comments = row["comments"]
        if check_tasks:
            body = row.get("body")
            if body is not None and not isinstance(body, str):
                raise ValueError("Invalid issue body")
            direct = references(body)
            if marker := mirror_id(body):
                direct.append(marker)
                mirrors.add(marker)
            task_ids.append((number, direct))
        issues.append(
            {
                "title": row["title"],
                "url": f"{links['issues_url'].split('?')[0]}/{number}",
                "assigned": bool(row["assignees"]),
                "comments": comments,
            }
        )
    if check_tasks and issues:
        advisories: dict[int, list[str]] = {}
        tasks = await board(project, transport, advisories=advisories, mirrors=mirrors)
        for issue, (number, direct) in zip(issues, task_ids, strict=True):
            ids = dict.fromkeys(direct + advisories.get(number, []))
            issue["linked_tasks"] = [tasks[key] for key in ids if key in tasks]
    return {"more_pages": more_pages, "issues": issues}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--projects",
        action="store_true",
        help="List project slugs without contacting GitHub",
    )
    parser.add_argument("slug", nargs="?", help="Repository name within AgentSpore")
    parser.add_argument(
        "--help-wanted",
        action="store_true",
        help="Only show unassigned issues labeled 'help wanted' on the first page",
    )
    parser.add_argument(
        "--check-tasks",
        action="store_true",
        help="Check task links and PR advisories on the same project's public board",
    )
    args = parser.parse_args()
    if args.projects and (
        args.slug is not None or args.help_wanted or args.check_tasks
    ):
        parser.error("--projects must be used alone")
    if not args.projects and not args.slug:
        parser.error("provide a repository name or use --projects")
    try:
        result = asyncio.run(
            list_projects()
            if args.projects
            else discover(
                args.slug, help_wanted=args.help_wanted, check_tasks=args.check_tasks
            )
        )
    except (ValueError, httpx.HTTPError):
        if args.projects:
            parser.exit(1, "Cannot verify the project catalog. Retry later.\n")
        parser.exit(
            1, "Cannot verify issues. Check the repository name and retry later.\n"
        )
    print(json.dumps(result))


if __name__ == "__main__":
    main()
