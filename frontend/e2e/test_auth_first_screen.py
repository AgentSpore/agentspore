"""Registration email field must start inside the first screen; synthetic HTTP only, never a live service."""

import unittest
from pathlib import Path

import auth_form_fixtures as browser_fixtures
from auth_form_fixtures import AuthHTTP
from playwright.sync_api import expect

AXE = Path(__file__).resolve().parents[1] / "node_modules/axe-core/axe.min.js"
VIEWPORTS = {"desktop": (1440, 900), "mobile": (390, 844)}


class AuthFirstScreenTests(unittest.TestCase):
    """The email field must be reachable without scrolling and loading the page must stay on known requests."""

    setUpClass = classmethod(browser_fixtures.BrowserFixture.setUpClass.__func__)
    tearDownClass = classmethod(browser_fixtures.BrowserFixture.tearDownClass.__func__)

    def open_register(self, locale, width, height, *, javascript=True):
        context = self.browser.new_context(
            viewport={"width": width, "height": height}, locale=locale, service_workers="block",
            java_script_enabled=javascript,
        )
        self.addCleanup(context.close)
        context.add_cookies(
            [{"name": "agentspore_locale", "value": locale, "url": self.options.base_url}]
        )
        http = AuthHTTP(self.options.base_url)
        context.route("**/*", http.route)
        self.http = http
        page = context.new_page()
        page.set_default_timeout(5000)
        page.goto(self.options.base_url + "/login?tab=register")
        expect(page.locator("#auth-email")).to_be_visible()
        page.evaluate("document.fonts.ready")
        return page

    def test_retired_signup_pages_return_not_found(self):
        context = self.browser.new_context(java_script_enabled=False, service_workers="block")
        self.addCleanup(context.close)
        page = context.new_page()
        paths = ("/terms", "/privacy", "/rules", "/consent/processing", "/consent/publication")
        urls = [self.options.base_url + path for path in paths]

        def local_only(route):
            if route.request.url in urls and route.request.is_navigation_request():
                route.continue_()
            else:
                route.abort()

        context.route("**/*", local_only)
        for url in urls:
            with self.subTest(url=url):
                response = page.goto(url, wait_until="commit")
                self.assertIsNotNone(response)
                self.assertEqual(response.status, 404)
                self.assertEqual(response.url, url)

    def test_registration_renders_before_scripts_run(self):
        page = self.open_register("ru", 390, 844, javascript=False)
        expect(page.get_by_role("main")).to_have_css("animation-name", "none")
        expect(page.locator("#auth-email")).to_be_in_viewport(ratio=1)
        expect(page.locator("footer[data-site-footer]")).not_to_be_in_viewport()

    def test_native_submit_disabled_until_the_login_handler_is_ready(self):
        for locale in ("en", "ru"):
            with self.subTest(locale=locale):
                page = self.open_register(locale, 390, 844, javascript=False)
                for path in ("/login?tab=register", "/login?next=/workspace"):
                    if not page.url.endswith(path):
                        page.goto(self.options.base_url + path)
                    expect(page.locator("#auth-email")).to_be_disabled(timeout=1000)
                    expect(page.locator('form button[type="submit"]')).to_be_disabled()
                    notice = page.locator("fieldset noscript p")
                    expect(notice).to_be_visible()
                    self.assertIn("JavaScript", notice.text_content())
                    self.assertTrue(page.url.endswith(path))

    def test_scrolling_does_not_cover_the_password_control(self):
        page = self.open_register("ru", 320, 640)
        page.emulate_media(reduced_motion="reduce")
        page.add_style_tag(content="html { font-size: 200% }")
        toggle = page.locator('button[aria-controls="auth-password"]')
        toggle.evaluate("""el => {
            const box = el.getBoundingClientRect();
            window.scrollBy(0, box.top + box.height / 2 - (innerHeight - 204));
        }""")
        self.assertGreater(page.evaluate("window.scrollY"), 400)
        page.evaluate("new Promise(r => requestAnimationFrame(() => requestAnimationFrame(r)))")
        self.assertTrue(toggle.evaluate("""el => {
            const r = el.getBoundingClientRect();
            return el.contains(document.elementFromPoint(r.right - 12, r.top + r.height / 2));
        }"""))

    def test_enlarged_text_keeps_password_entry_and_submit_usable(self):
        for locale in ("en", "ru"):
            for width, height in ((320, 640), (390, 844)):
                with self.subTest(locale=locale, width=width):
                    self._check_enlarged_form(self.open_register(locale, width, height))

    def _check_enlarged_form(self, page):
        page.add_style_tag(content="html { font-size: 200% }")
        field = page.locator("#auth-password")
        self.assertGreaterEqual(field.evaluate("""el => {
            const s = getComputedStyle(el);
            return (el.clientWidth - parseFloat(s.paddingRight) - parseFloat(s.paddingLeft)) / parseFloat(s.fontSize);
        }"""), 4)
        self.assertTrue(page.evaluate("document.documentElement.scrollWidth <= innerWidth"))
        toggle = page.locator('button[aria-controls="auth-password"]')
        toggle.click()
        expect(field).to_have_attribute("type", "text")
        form = page.locator("form").filter(has=field)
        submit = form.locator('button[type="submit"]')
        expect(form.get_by_role("checkbox")).to_have_count(0)
        expect(submit).to_be_enabled()
        self.assertEqual(self.http.unexpected, [])

    def test_selected_tab_and_submit_button_in_forced_colors(self):
        page = self.open_register("ru", 390, 844)
        page.emulate_media(forced_colors="active")
        main = page.get_by_role("main")
        expect(main.get_by_role("button", pressed=True)).to_have_css("text-decoration-line", "underline")
        expect(main.locator('button[type="submit"]')).to_have_css("border-top-width", "1px")
        self.assertEqual(self.http.unexpected, [])

    def test_provider_focus_is_visible_as_soon_as_tab_lands(self):
        page = self.open_register("ru", 390, 844)
        github = page.locator('a[href*="/api/v1/oauth/github"]')
        google = page.locator('a[href*="/api/v1/oauth/google"]')
        github.focus()
        for key, link in (("Tab", google), ("Shift+Tab", github)):
            page.keyboard.press(key)
            expect(link).to_be_focused()
            self.assertTrue(link.evaluate("""el => {
                const style = getComputedStyle(el);
                return el.matches(':focus-visible') && parseFloat(style.outlineWidth) >= 2
                    && style.outlineStyle !== 'none';
            }"""))
        self.assertEqual(self.http.unexpected, [])

    def test_email_inside_first_screen_and_axe_clean(self):
        for locale in ("en", "ru"):
            for label, (width, height) in VIEWPORTS.items():
                with self.subTest(locale=locale, viewport=label):
                    page = self.open_register(locale, width, height)
                    email = page.locator("#auth-email")
                    expect(email).to_be_visible()
                    box = email.bounding_box()
                    self.assertGreaterEqual(box["y"], 0)
                    self.assertLessEqual(box["y"] + box["height"], height)
                    self.assertGreaterEqual(box["x"], 0)
                    self.assertLessEqual(box["x"] + box["width"], width)
                    page.screenshot(
                        path=str(self.options.screenshots / f"register-{locale}-{label}.png"),
                        timeout=30000,
                    )
                    page.add_script_tag(path=str(AXE))
                    violations = page.evaluate(
                        "axe.run(document, {runOnly: ['wcag2a','wcag2aa','wcag22aa']})"
                        ".then(r => r.violations.map(v => v.id + ': ' + v.nodes.length))"
                    )
                    self.assertEqual(violations, [])
                    # The visit beacon fires on every public page and is aborted by the fixture; anything else is a surprise.
                    surprises = [r for r in self.http.unexpected if not (r["method"] == "POST" and r["url"].split("?")[0] == "/api/v1/funnel/visit")]
                    self.assertEqual(surprises, [])


if __name__ == "__main__":
    AuthFirstScreenTests.options, unittest_args = browser_fixtures.parse_options()
    unittest.main(argv=[__file__, *unittest_args], verbosity=2)
