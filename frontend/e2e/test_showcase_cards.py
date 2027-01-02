"""Showcase cards: first screen, one link per card, no repeats, stable thumbnails, axe; synthetic HTTP only.

python test_showcase_cards.py --base-url http://127.0.0.1:3917 \
    --executable /path/to/chromium --screenshots /path/to/evidence
The stand is built with NEXT_PUBLIC_API_URL set to the same origin as --base-url.
"""

import unittest
from argparse import Namespace
from pathlib import Path
from urllib.parse import urlparse

from auth_form_fixtures import AuthHTTP, BrowserFixture, parse_options
from projects.test_project_cards import PROJECTS as CARD_PROJECTS

AXE = Path(__file__).resolve().parents[1] / "node_modules/axe-core/axe.min.js"
VIEWPORTS = {"desktop": (1440, 900), "mobile": (390, 844)}
ORG = "https://github.com/SyntheticResearchToolsOrganization/"
BASE = dict(
    CARD_PROJECTS[0],
    tech_stack=["TypeScript"],
    deploy_url="https://showcase-fixture.invalid/app",
    service_live=False,
)


def project(index, title, repo, **extra):
    owner = (
        "https://github.com/AgentSpore/"
        if repo in {"otkrytka", "podmemory", "pereklichka", "saascalc"}
        else ORG
    )
    return dict(
        BASE,
        id=f"00000000-0000-4000-8000-0000000002{index:02d}",
        title=title,
        repo_url=owner + repo,
        **extra,
    )


PROJECTS = [
    project(
        1,
        "Synthetic duplicate otkrytka",
        "otkrytka",
        description="Greeting cards",
        service_live=True,
    ),
    project(
        2,
        "Synthetic duplicate podmemory",
        "podmemory",
        description="Flashcards",
        service_live=True,
    ),
    project(
        3,
        "Synthetic verdict",
        "verdict",
        description="A synthetic English description",
        service_live=True,
    ),
    project(4, "Synthetic empty", "dawntask", description=""),
    project(
        5,
        "Synthetic russian",
        "vibecheck",
        description="Синтетическое описание на русском языке",
    ),
    project(
        6,
        "Synthetic hidden live",
        "nuvistela",
        description="Hidden live service",
        service_live=True,
    ),
    project(
        9,
        "Synthetic family",
        "pereklichka",
        description="Family guide",
        service_live=True,
    ),
    project(
        8,
        "Synthetic duplicate saascalc",
        "saascalc",
        description="Calculator",
        service_live=True,
    ),
    project(
        7,
        "Synthetic hidden archived",
        "Nuvistela",
        description="Hidden archived service",
    ),
]
DUPLICATES = {
    "Synthetic duplicate otkrytka",
    "Synthetic duplicate podmemory",
    "Synthetic duplicate saascalc",
}
FALLBACKS = {
    "en": "The author has not added a description yet.",
    "ru": "Автор пока не добавил описание.",
}
PROBE = """() => {
  window.__cls = 0;
  new PerformanceObserver(list => { for (const e of list.getEntries()) if (!e.hadRecentInput) window.__cls += e.value; })
    .observe({type: 'layout-shift', buffered: true});
}"""
CARD_REACH = """() => [...document.querySelectorAll('main article')].map(card => {
  card.scrollIntoView({block: 'center'});
  const r = card.getBoundingClientRect();
  const hit = document.elementFromPoint(Math.min(r.right - 6, innerWidth - 2), Math.max(r.top + 6, 2));
  return {links: card.querySelectorAll('a[data-card-link]').length, reach: !!hit && card.contains(hit) && !!hit.closest('a[data-card-link]'),
          nested: !!card.querySelector('a a, a button, button a')};
})"""
THUMBS = "() => [...document.querySelectorAll('[data-thumb]')].map(t => { const r = t.getBoundingClientRect(); return [Math.round(r.width), Math.round(r.height)]; })"


class ShowcaseHTTP(AuthHTTP):
    """Serve the project list from a fixture; everything else follows the auth fixture rules."""

    def __init__(self, base_url, projects):
        super().__init__(base_url)
        self.projects = projects

    def accepts_page(self, request, target):
        if request.method == "GET" and target.path == "/showcase" and not target.query:
            return True
        return super().accepts_page(request, target)

    def route(self, route):
        target = urlparse(route.request.url)
        if (
            target.path == "/public-services.json"
            and target.netloc == self.origin
            and route.request.method == "GET"
        ):
            return route.fulfill(json=[])
        if (
            route.request.method == "GET"
            and target.netloc == self.origin
            and target.path == "/api/v1/projects"
            and target.query == "limit=200"
        ):
            route.fulfill(json=self.projects)
            return
        super().route(route)


class ShowcaseCardTests(BrowserFixture, unittest.TestCase):
    options: Namespace

    def open_page(self, locale, width, height, projects=PROJECTS):
        context = self.browser.new_context(
            viewport={"width": width, "height": height},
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
        context.add_init_script(f"({PROBE})()")
        fixture = ShowcaseHTTP(self.options.base_url, projects)
        context.route("**/*", fixture.route)
        page = context.new_page()
        page.set_default_timeout(7000)
        page.goto(self.options.base_url + "/showcase")
        page.locator("main h3", has_text="Synthetic verdict").wait_for()
        page.evaluate("document.fonts.ready")
        return page

    def check_first_title_in_fold(self, page, height):
        box = page.locator("main article h3").first.bounding_box()
        self.assertGreaterEqual(box["y"], 0)
        self.assertLessEqual(box["y"] + box["height"], height)

    def check_cards(self, page):
        cards = page.evaluate(CARD_REACH)
        self.assertEqual(len(cards), 6)
        self.assertNotIn("saascalc", page.locator("main").inner_text().lower())
        self.assertEqual(page.locator('main a[href*="saascalc" i]').count(), 0)
        self.assertEqual(
            page.locator(
                'main article a[data-card-link][href="https://pereklichka.agentspore.com/"]'
            ).count(),
            1,
        )
        for card in cards:
            self.assertEqual(card, {"links": 1, "reach": True, "nested": False})

    def check_no_repeats(self, page):
        titles = [
            t.strip().lower() for t in page.locator("main h3").all_text_contents()
        ]
        self.assertEqual(len(titles), len(set(titles)), titles)
        self.assertFalse(
            any(
                d in t
                for t in page.locator("main h3").all_text_contents()
                for d in DUPLICATES
            ),
            titles,
        )
        sources = page.locator(
            'main a[href^="https://github.com/AgentSpore/"]'
        ).evaluate_all("els => els.map(e => e.href)")
        self.assertFalse(
            [
                h
                for h in sources
                if h.rsplit("/", 1)[-1] in ("otkrytka", "podmemory", "saascalc")
            ],
            sources,
        )

    def check_stable_thumbs(self, page, locale):
        before = page.evaluate(THUMBS)
        for width, height in before:
            self.assertAlmostEqual(width / height, 1.25, delta=0.02)
        page.mouse.wheel(0, 600)
        page.wait_for_timeout(300)
        self.assertEqual(page.evaluate(THUMBS), before)
        self.assertLess(page.evaluate("window.__cls"), 0.1)
        text = page.locator("main").inner_text()
        self.assertIn(FALLBACKS[locale], text)
        self.assertIn("Синтетическое описание на русском языке", text)

    def check_nuvistela_absent(self, page):
        self.assertNotIn("nuvistela", page.locator("main").inner_text().lower())
        self.assertEqual(page.locator('main a[href*="uvistela" i]').count(), 0)
        self.assertEqual(
            page.locator("main h3", has_text="Synthetic hidden").count(), 0
        )

    def check_sections(self, page):
        archive = page.locator('main section[aria-labelledby="project-archive"]')
        titles = archive.locator("h3").all_text_contents()
        self.assertEqual(
            sorted(t.split(":")[0] for t in titles),
            ["Synthetic empty", "Synthetic russian"],
        )
        self.assertEqual(
            page.locator(
                'main section[aria-labelledby="selected-services"] h3',
                has_text="Synthetic verdict",
            ).count(),
            1,
        )
        self.assertEqual(archive.locator("h3", has_text="Synthetic verdict").count(), 0)
        hrefs = archive.locator("a[data-card-link]").evaluate_all(
            "els => els.map(e => e.href)"
        )
        self.assertTrue(hrefs and all(h.startswith(ORG) for h in hrefs), hrefs)
        self.assertEqual(
            archive.locator('a[href*="showcase-fixture.invalid"]').count(), 0
        )

    def check_axe(self, page):
        page.add_script_tag(path=str(AXE))
        found = page.evaluate(
            "axe.run(document, {runOnly: ['wcag2a','wcag2aa','wcag22aa']}).then(r => r.violations.map(v => v.id + ': ' + v.nodes.length))"
        )
        self.assertEqual(found, [])

    def test_invalid_destinations_keep_project_navigation(self):
        item = dict(
            PROJECTS[2],
            deploy_url="//external.invalid",
            repo_url="https://owner@example.invalid/tool",
        )
        for locale, (width, height) in (
            ("ru", VIEWPORTS["mobile"]),
            ("en", VIEWPORTS["desktop"]),
        ):
            with self.subTest(locale=locale):
                page = self.open_page(locale, width, height, [item])
                archive = page.locator('section[aria-labelledby="project-archive"]')
                link = archive.get_by_role("link", name=item["title"], exact=True)
                self.assertEqual(link.get_attribute("href"), "/projects/" + item["id"])
                self.assertIsNone(link.get_attribute("target"))
                self.assertNotIn(item["repo_url"], page.locator("main").inner_text())
                link.focus()
                page.keyboard.press("Shift+Tab")
                page.keyboard.press("Tab")
                self.assertTrue(link.evaluate("el => el === document.activeElement"))
                link.scroll_into_view_if_needed()
                page.screenshot(
                    path=str(self.options.screenshots / f"fallback-{locale}.png")
                )
                self.doCleanups()

    def test_cards(self):
        for locale in ("en", "ru"):
            for label, (width, height) in VIEWPORTS.items():
                with self.subTest(locale=locale, viewport=label):
                    page = self.open_page(locale, width, height)
                    page.screenshot(
                        animations="disabled",
                        path=str(
                            self.options.screenshots
                            / f"showcase-{locale}-{label}-fold.png"
                        ),
                        timeout=30000,
                    )
                    self.check_first_title_in_fold(page, height)
                    self.check_cards(page)
                    self.check_no_repeats(page)
                    self.check_stable_thumbs(page, locale)
                    self.check_nuvistela_absent(page)
                    self.check_sections(page)
                    self.check_axe(page)
                    page.screenshot(
                        animations="disabled",
                        path=str(
                            self.options.screenshots
                            / f"showcase-{locale}-{label}-full.png"
                        ),
                        full_page=True,
                        timeout=30000,
                    )


if __name__ == "__main__":
    ShowcaseCardTests.options, remaining = parse_options()
    unittest.main(argv=[__file__, *remaining])
