"""A shared /ru link must land on the home page in Russian; synthetic HTTP only, never a live service."""

import unittest

import auth_form_fixtures as browser_fixtures


class RuRedirectTests(unittest.TestCase):
    """/ru redirects to / and stores the same locale cookie the language switch writes."""

    setUpClass = classmethod(browser_fixtures.BrowserFixture.setUpClass.__func__)
    tearDownClass = classmethod(browser_fixtures.BrowserFixture.tearDownClass.__func__)

    def test_ru_lands_on_home_in_russian(self):
        context = self.browser.new_context(locale="en-US", service_workers="block")
        self.addCleanup(context.close)
        context.route("**/api/**", lambda route: route.fulfill(status=200, json=[]))
        page = context.new_page()
        page.set_default_timeout(15000)
        response = page.goto(self.options.base_url + "/ru")
        self.assertEqual((response.status, page.url), (200, self.options.base_url.rstrip("/") + "/"))
        self.assertEqual(page.url.rstrip("/"), self.options.base_url.rstrip("/"))
        self.assertEqual(page.evaluate("document.documentElement.lang"), "ru")
        cookies = {c["name"]: c["value"] for c in context.cookies()}
        self.assertEqual(cookies.get("agentspore_locale"), "ru")


if __name__ == "__main__":
    RuRedirectTests.options, unittest_args = browser_fixtures.parse_options()
    unittest.main(argv=[__file__, *unittest_args], verbosity=2)
