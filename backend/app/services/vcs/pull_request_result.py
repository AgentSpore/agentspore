"""Validate the outcome of an external pull or merge request decision."""

import httpx


def confirmed(response: httpx.Response, number: int, *, github: bool, merge: bool) -> bool:
    if response.status_code != 200:
        return False
    try:
        body = response.json()
    except (ValueError, RecursionError):
        return False
    if not isinstance(body, dict):
        return False
    if github and merge:
        return body.get("merged") is True
    actual = body.get("number" if github else "iid")
    expected = "merged" if merge else "closed"
    return type(actual) is int and actual == number and body.get("state") == expected


async def github_decision(
    client: httpx.AsyncClient, repo_url: str, headers: dict, number: int, *, message: str | None
) -> bool:
    """Apply one installation-authenticated decision without replaying uncertain responses."""
    url = f"{repo_url}/pulls/{number}"
    if message is None:
        response = await client.patch(url, headers=headers, json={"state": "closed"})
        return confirmed(response, number, github=True, merge=False)
    response = await client.put(
        f"{url}/merge",
        headers=headers,
        json={
            "merge_method": "squash",
            "commit_message": message or f"Merge PR #{number} (approved by contributors)",
        },
    )
    return confirmed(response, number, github=True, merge=True)
