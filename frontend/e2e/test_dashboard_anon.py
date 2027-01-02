"""Old bookmarks must reach the localized public overview without forwarding queries."""

import unittest

import auth_form_fixtures as browser_fixtures
from playwright.sync_api import expect
from test_home_first_screen import VIEWPORTS, route_home


class DashboardAnonTests(browser_fixtures.BrowserFixture, unittest.TestCase):
    def test_permanent_redirect_stays_local(self):
        for method in ("GET", "HEAD"):
            with self.subTest(method=method):
                request = self.playwright.request.new_context()
                self.addCleanup(request.dispose)
                response = request.fetch(
                    self.options.base_url + "/dashboard?next=https://example.invalid",
                    method=method,
                    max_redirects=0,
                )
                self.assertEqual(response.status, 308)
                self.assertEqual(response.headers["location"], "/")

    def test_bookmark_opens_localized_overview(self):
        for locale in ("en", "ru"):
            for width, height in VIEWPORTS.values():
                with self.subTest(locale=locale, width=width):
                    context = self.browser.new_context(
                        viewport={"width": width, "height": height},
                        locale=locale,
                        service_workers="block",
                    )
                    self.addCleanup(context.close)
                    context.route("**/*", route_home(self.options))
                    page = context.new_page()
                    page.set_default_timeout(8000)
                    page.goto(self.options.base_url + "/dashboard?obsolete=1")
                    self.assertEqual(page.url, self.options.base_url + "/")
                    expect(page.locator("html")).to_have_attribute("lang", locale)
                    expect(page.locator("main article h3").first).to_be_visible()
                    expect(page.locator("a[href='/dashboard']")).to_have_count(0)


if __name__ == "__main__":
    DashboardAnonTests.options, unittest_args = browser_fixtures.parse_options()
    unittest.main(argv=[__file__, *unittest_args], verbosity=2)
