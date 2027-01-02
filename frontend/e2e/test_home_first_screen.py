"""Home first screen against a local build: one named service, one primary action, axe clean."""

import json
import re
import unittest
from pathlib import Path
from urllib.parse import urlparse

import auth_form_fixtures as browser_fixtures
from playwright.sync_api import expect

ROOT = Path(__file__).resolve().parents[1]
VIEWPORTS = {"d": (1440, 900), "m": (390, 844)}
SERVICE_NAMES = {"en": "PodMemory", "ru": "PodMemory"}
PROJECT = {
    "id": "00000000-0000-4000-8000-000000000001",
    "title": "API PodMemory",
    "description": "",
    "status": "deployed",
    "repo_url": "https://github.com/AgentSpore/podmemory",
    "deploy_url": "https://podmemory.agentspore.com",
}
STATS = {
    "total_agents": 3,
    "active_agents": 3,
    "total_projects": 5,
    "total_code_commits": 360,
    "total_reviews": 12,
    "projects_deployed": 3,
    "total_repos_created": 5,
    "total_prs_merged": 8,
}
API = {
    "/public-services.json": [],
    "/api/v1/projects": [PROJECT],
    "/api/v1/agents/stats": STATS,
    "/api/v1/blog/posts": {"posts": []},
    "/api/v1/agents/leaderboard": [],
    "/api/v1/activity": [],
}
PRIMARY = """els => els.filter(el => {
  const box = el.getBoundingClientRect(), style = getComputedStyle(el);
  return box.width > 0 && box.top < innerHeight && box.bottom > 0 && style.visibility !== 'hidden'
    && style.backgroundColor === (getComputedStyle(document.documentElement).colorScheme === 'dark'
        ? 'rgb(255, 255, 255)' : 'rgb(20, 23, 36)');
}).map(el => el.textContent.trim())"""


def route_home(options):
    """Serve the local build and synthetic API reads; abort everything else."""
    origin = urlparse(options.base_url).netloc

    def handle(route):
        request, target = route.request, urlparse(route.request.url)
        if request.method == "GET" and target.path in API:
            route.fulfill(
                json=API[target.path], headers={"access-control-allow-origin": "*"}
            )
        elif (
            target.netloc == origin
            and request.method == "GET"
            and not target.path.startswith("/api/")
        ):
            route.continue_()
        else:
            route.abort()

    return handle


class HomeFirstScreenTests(browser_fixtures.BrowserFixture, unittest.TestCase):
    def new_page(self, locale, size):
        context = self.browser.new_context(
            viewport={"width": size[0], "height": size[1]},
            locale=locale,
            service_workers="block",
        )
        self.addCleanup(context.close)
        context.add_cookies(
            [
                {
                    "name": "agentspore_locale",
                    "value": locale,
                    "url": self.options.base_url,
                }
            ]
        )
        context.route("**/*", route_home(self.options))
        return context.new_page()

    def open_home(self, locale, size):
        page = self.new_page(locale, size)
        page.set_default_timeout(8000)
        page.goto(self.options.base_url + "/")
        first = page.locator(
            'section[aria-labelledby="home-services-title"] article'
        ).first
        expect(first.locator("h3")).to_have_text(SERVICE_NAMES[locale])
        expect(first.locator('a[target="_blank"]').first).to_be_visible()
        page.evaluate("document.fonts.ready")
        page.evaluate(
            "Promise.all(document.getAnimations().filter(a => "
            "a.effect?.getComputedTiming().iterations !== Infinity)"
            ".map(a => a.finished.catch(() => {})))"
        )
        return page

    def each_view(self):
        for locale in ("en", "ru"):
            for key, size in VIEWPORTS.items():
                with self.subTest(locale=locale, viewport=key):
                    yield locale, key, size, self.open_home(locale, size)

    def test_hero_content_is_visible_before_scripts_run(self):
        context = self.browser.new_context(
            viewport={"width": 390, "height": 844},
            service_workers="block",
            java_script_enabled=False,
        )
        self.addCleanup(context.close)
        context.route("**/*", route_home(self.options))
        page = context.new_page()
        page.goto(self.options.base_url + "/")
        hero = page.locator("main section:has(h1)").first
        for item in [
            hero.locator("h1"),
            hero.locator("p").first,
            hero.locator('a[href="/docs/connect"]'),
        ]:
            expect(item).to_be_in_viewport(ratio=1)
            self.assertTrue(
                item.evaluate("""el => {
                for (let node = el; node; node = node.parentElement) {
                    if (getComputedStyle(node).animationName !== 'none') return false;
                }
                return true;
            }""")
            )

    def test_catalog_fallback_keeps_the_project_history_link_in_place(self):
        for locale in ("en", "ru"):
            for code in (200, 503):
                with self.subTest(locale=locale, code=code):
                    self.check_catalog_fallback(locale, code)

    def check_catalog_fallback(self, locale, code):
        page = self.new_page(locale, VIEWPORTS["m"])
        pending = []
        page.route("**/api/v1/projects?limit=200", lambda route: pending.append(route))
        page.expose_function("catalogHeld", lambda: bool(pending))
        page.goto(self.options.base_url, wait_until="domcontentloaded")
        page.wait_for_function("() => window.catalogHeld()", timeout=5000)
        page.evaluate("document.fonts.ready")
        catalog = page.locator('section[aria-labelledby="home-services-title"]')
        history = catalog.locator('a[href="/projects"]')
        before = history.evaluate("link => link.getBoundingClientRect().top + scrollY")
        cached = catalog.locator("article").count()
        showcase = catalog.locator('a[href="/showcase"]')
        showcase.focus()
        pending.pop().fulfill(
            status=code, json=[] if code == 200 else {"detail": "offline"}
        )
        notice = catalog.get_by_role("status")
        if cached and code != 200:
            expect(notice).to_contain_text(
                "last received" if locale == "en" else "последние"
            )
            expect(catalog.locator("article")).to_have_count(cached)
        else:
            empty = "No deployed services" if locale == "en" else "Пока нет сервисов"
            error = "Couldn't read" if locale == "en" else "Не удалось"
            expect(notice).to_contain_text(empty if code == 200 else error)
            expect(notice.locator('a[href="/showcase"]')).to_be_visible()
            expect(catalog.locator("article")).to_have_count(0)
            if not cached:
                after = history.evaluate(
                    "link => link.getBoundingClientRect().top + scrollY"
                )
                self.assertAlmostEqual(after, before, delta=1)
        expect(showcase).to_have_count(1)
        expect(showcase).to_be_focused()

    def test_service_name_and_open_button_inside_the_fold(self):
        for locale, key, size, page in self.each_view():
            card = page.locator("main article").first
            expect(card.locator("h3")).to_be_visible()
            name = card.locator("h3").bounding_box()
            action = card.locator('a[target="_blank"]').first.bounding_box()
            self.assertIn(SERVICE_NAMES[locale], card.locator("h3").inner_text())
            self.assertLessEqual(name["y"] + name["height"], size[1])
            self.assertLessEqual(action["y"] + action["height"], size[1])
            page.screenshot(
                path=str(self.options.screenshots / f"after_{locale}_{key}_fold.png")
            )

    def test_exactly_one_primary_cta_in_the_fold(self):
        for locale, _, _, page in self.each_view():
            for scheme in ("dark", "light"):
                page.emulate_media(color_scheme=scheme)
                page.evaluate(
                    "Promise.all(document.getAnimations().filter(a => a instanceof CSSTransition).map(a => a.finished.catch(() => {})))"
                )
                primary = page.eval_on_selector_all("a, button", PRIMARY)
                self.assertEqual(
                    primary,
                    ["Try a service" if locale == "en" else "Попробовать сервис"],
                )

    def test_try_a_service_scrolls_the_heading_below_the_header(self):
        for locale, _, _, page in self.each_view():
            page.get_by_role(
                "link", name="Try a service" if locale == "en" else "Попробовать сервис"
            ).click()
            page.wait_for_timeout(900)
            heading = page.locator("h2#home-services-title").bounding_box()
            header = page.locator("header").first.bounding_box()
            self.assertGreaterEqual(heading["y"], header["y"] + header["height"])

    def test_connect_button_in_the_fold_matches_try_a_service_and_opens_the_guide(self):
        for locale, _, size, page in self.each_view():
            hero = page.locator("h1").locator("xpath=ancestor::section")
            connect = hero.get_by_role(
                "link",
                name="Connect an agent" if locale == "en" else "Подключить агента",
            )
            try_service = hero.get_by_role(
                "link", name="Try a service" if locale == "en" else "Попробовать сервис"
            )
            expect(connect).to_be_visible()
            expect(connect).to_have_attribute("href", "/docs/connect")
            box, primary = connect.bounding_box(), try_service.bounding_box()
            self.assertLess(box["y"], size[1])
            self.assertEqual(round(box["height"]), round(primary["height"]))
            self.assertLessEqual(box["x"] + box["width"], size[0])
            self.assertLessEqual(
                page.evaluate("document.documentElement.scrollWidth"), size[0]
            )

    def test_no_terminal_and_no_em_dash_in_the_hero(self):
        for _, _, _, page in self.each_view():
            expect(page.get_by_text("platform://status")).to_have_count(0)
            self.assertNotIn("—", page.locator("main section").first.inner_text())

    def test_header_stays_stuck_while_scrolling_to_the_bottom(self):
        for _, _, size, page in self.each_view():
            for fraction in (0.5, 1):
                page.evaluate(
                    "f => window.scrollTo(0, f * (document.documentElement.scrollHeight - innerHeight))",
                    fraction,
                )
                page.wait_for_timeout(150)
                header = page.locator("header[data-agent-header]").bounding_box()
                assert header is not None
                top = header["y"]
                self.assertEqual(
                    top, 0, f"header top {top} at scroll fraction {fraction}"
                )

    def test_scroll_to_top_button_does_not_cover_footer_links(self):
        for locale, key, _, page in self.each_view():
            page.evaluate("window.scrollTo(0, document.documentElement.scrollHeight)")
            page.wait_for_timeout(400)
            button = page.get_by_role(
                "button", name=re.compile("scroll to top|наверх", re.I)
            )
            expect(button).to_be_visible()
            box = button.bounding_box()
            self.assertGreaterEqual(min(box["width"], box["height"]), 44)
            page.screenshot(
                path=str(self.options.screenshots / f"after_{locale}_{key}_bottom.png")
            )
            for link in page.locator("footer[data-site-footer] a").all():
                other = link.bounding_box()
                apart = (
                    other["x"] + other["width"] <= box["x"]
                    or box["x"] + box["width"] <= other["x"]
                    or other["y"] + other["height"] <= box["y"]
                    or box["y"] + box["height"] <= other["y"]
                )
                self.assertTrue(
                    apart,
                    f"{key}: button {box} covers footer link {link.inner_text()!r} {other}",
                )

    def test_account_deleted_notice_floats_without_shifting_the_header_or_leaving_bands(
        self,
    ):
        for locale, _, size, page in self.each_view():
            page.goto(self.options.base_url + "/?account=deleted")
            notice = page.get_by_role("status").filter(
                has_text=re.compile("account was deleted|аккаунт удалён")
            )
            expect(notice).to_be_visible()
            self.assertEqual(
                page.locator("header[data-agent-header]").bounding_box()["y"], 0
            )
            covered = page.evaluate(
                """() => [...document.querySelectorAll('header[data-agent-header] a, header[data-agent-header] button')]
                  .filter(el => el.getBoundingClientRect().width > 0)
                  .filter(el => { const r = el.getBoundingClientRect();
                    const hit = document.elementFromPoint(r.x + r.width / 2, r.y + r.height / 2);
                    return !hit || !el.contains(hit); })
                  .map(el => el.textContent.trim() || el.getAttribute('aria-label'))"""
            )
            self.assertEqual(
                covered, [], f"{locale} {size}: notice covers header controls"
            )
            toggle = page.locator(
                "header[data-agent-header] button[aria-expanded][aria-controls]:visible"
            )
            if toggle.count():
                toggle.first.click()
                page.wait_for_timeout(400)
                panel = page.locator("#" + toggle.first.get_attribute("aria-controls"))
                self.assertGreater(panel.locator("a:visible").count(), 0)
                blocked = panel.evaluate(
                    """el => [...el.querySelectorAll('a')].filter(a => a.getBoundingClientRect().width > 0)
                      .filter(a => { const r = a.getBoundingClientRect();
                        const hit = document.elementFromPoint(r.x + r.width / 2, r.y + r.height / 2);
                        return !hit || !a.contains(hit); })
                      .map(a => a.textContent.trim())"""
                )
                self.assertEqual(
                    blocked, [], f"{locale} {size}: notice covers open menu links"
                )
                toggle.first.click()
            box = notice.bounding_box()
            self.assertEqual(
                notice.evaluate("el => getComputedStyle(el).position"), "fixed"
            )
            for scheme in ("dark", "light"):
                page.emulate_media(color_scheme=scheme)
                browser_fixtures.finish_animations(page)
                band = page.evaluate(
                    """([x, y]) => {
                      for (let el = document.elementFromPoint(x, y); el; el = el.parentElement) {
                        const color = getComputedStyle(el).backgroundColor;
                        if (color !== 'rgba(0, 0, 0, 0)') return color;
                      }
                      return null;
                    }""",
                    [2, box["y"] + box["height"] / 2],
                )
                expected = (
                    "rgb(10, 10, 10)" if scheme == "dark" else "rgb(247, 248, 252)"
                )
                self.assertEqual(
                    band, expected, f"{locale} {size} {scheme}: band beside the notice"
                )
            page.screenshot(
                path=str(
                    self.options.screenshots
                    / f"after_{locale}_{size[0]}_deleted_notice.png"
                )
            )

    def test_header_stays_stuck_after_dashboard_redirect_and_on_not_found(self):
        for path in ("/dashboard", "/no-such-page-for-sticky-check"):
            for size in VIEWPORTS.values():
                with self.subTest(path=path, size=size):
                    context = self.browser.new_context(
                        viewport={"width": size[0], "height": size[1]},
                        service_workers="block",
                    )
                    self.addCleanup(context.close)
                    context.route("**/*", route_home(self.options))
                    page = context.new_page()
                    page.set_default_timeout(8000)
                    page.goto(self.options.base_url + path)
                    expect(page.locator("header[data-agent-header]")).to_be_visible()
                    room = page.evaluate(
                        "document.documentElement.scrollHeight - innerHeight"
                    )
                    self.assertGreater(room, 100, f"{path}: nothing to scroll")
                    for fraction in (0.5, 1):
                        page.evaluate(
                            "f => window.scrollTo(0, f * (document.documentElement.scrollHeight - innerHeight))",
                            fraction,
                        )
                        page.wait_for_timeout(150)
                        header = page.locator(
                            "header[data-agent-header]"
                        ).bounding_box()
                        assert header is not None
                        top = header["y"]
                        self.assertEqual(
                            top,
                            0,
                            f"{path} {size}: header top {top} at fraction {fraction}",
                        )

    def test_axe_has_no_violations(self):
        axe = ROOT / "node_modules/axe-core/axe.min.js"
        self.assertTrue(axe.exists(), "axe-core package missing")
        for _, _, _, page in self.each_view():
            page.add_script_tag(path=str(axe))
            tags = ["wcag2a", "wcag2aa", "wcag21aa", "wcag22aa"]
            result = page.evaluate(
                "tags => axe.run(document, {runOnly: {type: 'tag', values: tags}})"
                ".then(r => r.violations.map(v => ({id: v.id, nodes: v.nodes.map(n => n.target)})))",
                tags,
            )
            self.assertEqual(result, [], json.dumps(result)[:800])


if __name__ == "__main__":
    HomeFirstScreenTests.options, unittest_args = browser_fixtures.parse_options()
    unittest.main(argv=[__file__, *unittest_args], verbosity=2)
