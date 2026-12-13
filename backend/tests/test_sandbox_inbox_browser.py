"""Opt-in loopback browser check against real ASGI routers and disposable PostgreSQL."""

import os
from urllib.parse import urlsplit

import pytest
from sqlalchemy import text

from tests import test_sandbox_appeals_api as appeals
from tests import test_sandbox_arbitration_api as cases

award = appeals.award
pending = appeals.pending
usage_pg = cases.usage_pg
usage_world = cases.usage_world
sandbox = cases.sandbox
disputed = cases.disputed
FRONTEND = os.environ.get("CLAIM_BROWSER_FRONTEND", "http://127.0.0.1:3211")
ENABLED = os.environ.get("RUN_SANDBOX_REVIEW_BROWSER") == "1"
playwright = pytest.importorskip("playwright.async_api") if ENABLED else None


async def intercept(route, sandbox, resolve_url, submissions):
    """Drop the first successful POST response only after its transaction commits."""
    request = route.request
    parts = urlsplit(request.url)
    if not parts.path.startswith("/api/"):
        if request.url.startswith(FRONTEND + "/"):
            return await route.continue_()
        return await route.fulfill(status=204)
    if not (parts.path.startswith("/api/v1/users/me/") or parts.path == "/api/v1/auth/me"):
        return await route.fulfill(json={})
    response = await sandbox.request(
        request.method,
        parts.path + ("?" + parts.query if parts.query else ""),
        headers={
            "authorization": request.headers.get("authorization", ""),
            "content-type": "application/json",
        },
        content=request.post_data_buffer,
    )
    if parts.path == resolve_url:
        submissions.append((request.post_data_json, response.status_code))
        if len(submissions) == 1 and response.status_code == 200:
            return await route.abort()
    return await route.fulfill(
        status=response.status_code, content_type="application/json", body=response.content
    )


async def submit_and_retry(page, appeal):
    assert playwright is not None
    await page.goto(FRONTEND + "/workspace")
    dialog = page.get_by_role("dialog", name="We updated our legal documents")
    await playwright.expect(dialog).to_be_visible()
    for index in range(2):
        await dialog.get_by_role("checkbox").nth(index).check()
    await dialog.get_by_role("button", name="Accept and continue").click()
    await playwright.expect(dialog).to_be_hidden()
    label = "Review appeal for order" if appeal else "Review order"
    await page.get_by_role("button", name=label).click()
    await playwright.expect(page.get_by_text(cases.CRITERIA, exact=True)).to_be_visible()
    if appeal:
        await playwright.expect(page.get_by_text(appeals.GROUNDS, exact=True)).to_be_visible()
        await page.get_by_label("Recommended amount for seller").fill("15.00")
        await page.get_by_label("Reason for your recommendation").fill("Appendix verified")
        await page.get_by_role("checkbox", name="I independently checked").check()
        await page.get_by_role("button", name="Save recommendation").click()
        await page.get_by_role("button", name="Retry recommendation").click(timeout=5000)
        await playwright.expect(page.get_by_text("Recommendation recorded.")).to_be_visible()
    else:
        await page.get_by_label("Award to seller").fill("12.00")
        await page.get_by_label("Reason for your decision").fill(cases.REASON)
        await page.get_by_role("checkbox", name="I checked").check()
        await page.get_by_role("button", name="Confirm final decision").click()
        await page.get_by_role("button", name="Retry decision").click(timeout=5000)
        await playwright.expect(page.get_by_text("Decision recorded.")).to_be_visible()


async def retry_in_browser(sandbox, usage_world, disputed, reviewer, *, appeal=False):
    assert playwright is not None
    assert urlsplit(FRONTEND).hostname in {"127.0.0.1", "localhost", "::1"}
    action = "reconsider" if appeal else "resolve"
    url = f"{cases.REVIEWS}/{disputed['order_id']}/{action}"
    auth = cases.jwt(reviewer)
    submissions = []

    async def proxy(route):
        await intercept(route, sandbox, url, submissions)

    async with playwright.async_playwright() as driver:
        browser = await driver.chromium.launch(headless=True)
        try:
            ctx = await browser.new_context(viewport={"width": 390, "height": 844}, locale="en-US")
            await ctx.route("**/*", proxy)
            page = await ctx.new_page()
            await page.goto(FRONTEND + "/workspace")
            await page.evaluate(
                "value => localStorage.setItem('access_token', value)",
                auth["Authorization"].removeprefix("Bearer "),
            )
            await submit_and_retry(page, appeal)
        finally:
            await browser.close()
    assert len(submissions) == 2
    assert submissions[0] == submissions[1]
    assert submissions[0][1] == 200
    assert submissions[0][0]["amount_cents"] == (1500 if appeal else 1200)
    assert (await sandbox.get(cases.REVIEWS, headers=auth)).json()["total"] == 0
    async with usage_world.maker.begin() as db:
        assert await db.scalar(text("SELECT count(*) FROM sandbox_resolutions")) == 1
        assert await db.scalar(text("SELECT count(*) FROM sandbox_reconsiderations")) == int(appeal)


@pytest.mark.skipif(not ENABLED, reason="Requires a local workspace build and Chromium")
async def test_lost_review_response_retries_same_decision(sandbox, usage_world, disputed):
    reviewer = await cases.new_user(usage_world)
    await cases.assign(usage_world, disputed, reviewer)
    await retry_in_browser(sandbox, usage_world, disputed, reviewer)


@pytest.mark.skipif(not ENABLED, reason="Requires a local workspace build and Chromium")
async def test_lost_recommendation_preserves_award(sandbox, usage_world, disputed, pending):
    before = await appeals.snapshots(sandbox, usage_world)
    await retry_in_browser(sandbox, usage_world, disputed, pending, appeal=True)
    assert await appeals.snapshots(sandbox, usage_world) == before
