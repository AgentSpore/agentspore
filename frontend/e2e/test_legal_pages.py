"""Legal pages: 200 with a heading in EN and RU, and the footer links reach Terms, Privacy and Content rules.

Default build mode: the server-side API call has no reachable origin there, so the pages show their
error state (a heading too). Document content is covered by backend/tests/test_legal_docs.py and vitest.
"""

import unittest

import auth_form_fixtures as browser_fixtures
from auth_form_fixtures import AuthHTTP
from playwright.sync_api import expect

FOOTER_LINKS = {
    "en": {"Terms": "/terms", "Privacy": "/privacy", "Content rules": "/rules"},
    "ru": {"Соглашение": "/terms", "Конфиденциальность": "/privacy", "Правила контента": "/rules"},
}
PAGES = ("/terms", "/privacy", "/rules", "/consent/processing", "/consent/publication")
FOOTER_NAV = {"en": "Help and legal documents", "ru": "Помощь и юридические документы"}
OTHER_ERROR_TITLE = {"en": "Документ недоступен", "ru": "Document unavailable"}


class LegalHTTP(AuthHTTP):
    """AuthHTTP that also accepts the legal documents."""

    def accepts_page(self, request, target):
        if request.method == "GET" and target.path in PAGES and not target.query:
            return True
        return super().accepts_page(request, target)


class LegalPagesTests(unittest.TestCase):
    setUpClass = classmethod(browser_fixtures.BrowserFixture.setUpClass.__func__)
    tearDownClass = classmethod(browser_fixtures.BrowserFixture.tearDownClass.__func__)

    def open(self, path, locale):
        context = self.browser.new_context(
            viewport={"width": 1280, "height": 900}, locale=locale, service_workers="block"
        )
        self.addCleanup(context.close)
        context.add_cookies([{"name": "agentspore_locale", "value": locale, "url": self.options.base_url}])
        context.route("**/*", LegalHTTP(self.options.base_url).route)
        page = context.new_page()
        page.set_default_timeout(5000)
        response = page.goto(self.options.base_url + path)
        return page, response

    def test_each_page_returns_200_with_a_heading(self):
        for locale in ("en", "ru"):
            for path in PAGES:
                with self.subTest(locale=locale, path=path):
                    page, response = self.open(path, locale)
                    self.assertEqual(response.status, 200)
                    heading = page.get_by_role("heading", level=1)
                    expect(heading).to_be_visible()
                    self.assertNotEqual(heading.inner_text(), OTHER_ERROR_TITLE[locale])

    def test_footer_links_reach_the_legal_pages(self):
        for locale, links in FOOTER_LINKS.items():
            for label, href in links.items():
                with self.subTest(locale=locale, link=href):
                    page, _ = self.open("/privacy", locale)
                    footer = page.get_by_role("navigation", name=FOOTER_NAV[locale])
                    link = footer.get_by_role("link", name=label, exact=True)
                    self.assertEqual(link.get_attribute("href"), href)
                    link.click()
                    page.wait_for_url("**" + href)
                    expect(page.get_by_role("heading", level=1)).to_be_visible()


if __name__ == "__main__":
    LegalPagesTests.options, unittest_args = browser_fixtures.parse_options()
    unittest.main(argv=[__file__, *unittest_args], verbosity=2)
