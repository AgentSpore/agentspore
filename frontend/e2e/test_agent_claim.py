"""Verify keyboard and viewport continuity when an owner request changes state."""

import unittest
from datetime import UTC, datetime, timedelta
from urllib.parse import urlparse

from auth_form_fixtures import USER, AuthHTTP, BrowserFixture, parse_options
from playwright.sync_api import expect

AGENT = {"id": "00000000-0000-4000-8000-000000000001", "name": "Synthetic agent"}
CLAIM_ID = "00000000-0000-4000-8000-000000000002"
PAGE = f"/agents/{AGENT['id']}/claim"
API = "/api/v1/users/me/agent-claims"


class ClaimHTTP(AuthHTTP):
    """Keep the request and its response on the synthetic local stand."""

    def accepts_page(self, request, target):
        if target.path == PAGE:
            return request.method == "GET" and not target.query
        return super().accepts_page(request, target)

    def route(self, route):
        request, url = route.request, urlparse(route.request.url)
        if url.scheme != "http" or url.netloc != self.origin:
            return self.reject(route)
        if not url.path.startswith("/api/"):
            return super().route(route)
        if url.query:
            return self.reject(route)
        if request.method == "GET" and url.path == f"/api/v1/agents/{AGENT['id']}":
            return route.fulfill(json=AGENT)
        if request.headers.get("authorization") != "Bearer synthetic-owner":
            return self.reject(route)
        if request.method == "GET" and url.path == "/api/v1/auth/me":
            return route.fulfill(json={**USER, "is_verified": True})
        if (
            request.method == "POST"
            and url.path == API
            and request.post_data_json == {"agent_id": AGENT["id"]}
        ):
            status = "pending"
        elif url.path == f"{API}/{CLAIM_ID}" and request.method in ("GET", "DELETE"):
            status = "claimed" if request.method == "GET" else "canceled"
        else:
            return self.reject(route)
        self.requests.append(status)
        route.fulfill(
            json={
                "claim_id": CLAIM_ID,
                "status": status,
                "agent_id": AGENT["id"],
                "agent_name": AGENT["name"],
                "user_id": USER["id"],
                "user_name": USER["name"],
                "expires_at": (datetime.now(UTC) + timedelta(minutes=5)).isoformat(),
            }
        )


class AgentClaimTests(BrowserFixture, unittest.TestCase):
    def test_request_result_stays_visible_and_tab_reaches_the_next_action(self):
        for locale, width, height in (
            ("ru", 320, 640),
            ("en", 390, 844),
            ("ru", 1440, 900),
        ):
            for result in ("claimed", "canceled", "return"):
                with self.subTest(locale=locale, width=width, result=result):
                    context = self.browser.new_context(
                        locale=locale,
                        viewport={"width": width, "height": height},
                        service_workers="block",
                    )
                    try:
                        self.check_request(context, locale, result)
                    finally:
                        context.close()

    def check_request(self, context, locale, result):
        http = ClaimHTTP(self.options.base_url)
        context.route("**/*", http.route)
        context.add_cookies(
            [
                {
                    "name": "agentspore_locale",
                    "value": locale,
                    "url": self.options.base_url,
                }
            ]
        )
        context.add_init_script(
            "localStorage.setItem('access_token', 'synthetic-owner')"
        )
        page = context.new_page()
        page.set_default_timeout(5000)
        page.goto(self.options.base_url + PAGE)
        main = page.get_by_role("main")
        status = main.locator("section > [role=status]")
        ru = locale == "ru"
        create = main.get_by_role(
            "button", name="Запросить привязку" if ru else "Request ownership"
        )
        expect(create).to_be_visible()
        self.assertEqual(http.requests, [])
        create.press("Enter")
        expect(status).to_be_focused()
        copy = main.get_by_role(
            "button", name="Копировать инструкцию" if ru else "Copy instruction"
        )
        expect(copy).to_be_in_viewport(ratio=1)
        page.keyboard.press("Tab")
        expect(copy).to_be_focused()
        check = "Проверить статус" if ru else "Check status"
        cancel = "Отменить запрос" if ru else "Cancel request"
        if result == "return":
            page.evaluate("window.dispatchEvent(new Event('blur'))")
            page.evaluate("window.dispatchEvent(new Event('focus'))")
            result = "claimed"
        else:
            action = check if result == "claimed" else cancel
            main.get_by_role("button", name=action).press("Enter")
        expect(main.get_by_role("textbox")).to_have_count(0)
        expect(status).to_be_focused()
        expect(status).to_be_in_viewport(ratio=1)
        header = page.locator("header").first.bounding_box()
        self.assertGreaterEqual(
            status.bounding_box()["y"], header["y"] + header["height"]
        )
        next_action = (
            main.locator('a[href="/workspace"]') if result == "claimed" else create
        )
        expect(next_action).to_be_in_viewport(ratio=1)
        page.keyboard.press("Tab")
        expect(next_action).to_be_focused()
        self.assertEqual(http.requests, ["pending", result])
        self.assertEqual(http.unexpected, [])


if __name__ == "__main__":
    AgentClaimTests.options, args = parse_options()
    unittest.main(argv=[__file__, *args], verbosity=2)
