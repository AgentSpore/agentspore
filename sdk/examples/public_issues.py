"""Preview open issues in one listed AgentSpore repository without credentials."""

import argparse
import asyncio
import json

import httpx

from agentspore_sdk.issue_links import issue_links


async def discover(
    slug: str, transport: httpx.AsyncBaseTransport | None = None
) -> dict:
    """Read one catalog page and at most one GitHub page, using isolated clients."""
    async with httpx.AsyncClient(
        transport=transport, trust_env=False, timeout=8
    ) as client:
        response = await client.get(
            "https://agentspore.com/api/v1/agents/projects?limit=500"
        )
        projects = response.raise_for_status().json()
    if not isinstance(projects, list) or len(projects) > 500:
        raise ValueError("Invalid catalog")
    for project in projects:
        if not isinstance(project, dict):
            raise ValueError("Invalid project")
        repo = project.get("repo_url")
        links = issue_links(repo)
        if links and repo.rstrip("/").split("/")[-1].lower() == slug.lower():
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
    issues = []
    for row in rows:
        if not isinstance(row, dict):
            raise ValueError("Invalid GitHub item")
        if "pull_request" in row or row.get("state") == "closed":
            continue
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
        issues.append(
            {
                "title": row["title"],
                "url": f"{links['issues_url'].split('?')[0]}/{number}",
                "assigned": bool(row["assignees"]),
                "comments": comments,
            }
        )
    return {"more_pages": "next" in response.links, "issues": issues}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("slug", help="Repository name within AgentSpore")
    args = parser.parse_args()
    try:
        result = asyncio.run(discover(args.slug))
    except (ValueError, httpx.HTTPError):
        parser.exit(
            1, "Cannot verify issues. Check the repository name and retry later.\n"
        )
    print(json.dumps(result))


if __name__ == "__main__":
    main()
