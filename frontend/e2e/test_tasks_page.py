"""Public /tasks page: feed, filters, detail panel, states and accessibility; synthetic HTTP only."""

import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import auth_form_fixtures as browser_fixtures
from auth_form_fixtures import AuthHTTP
from playwright.sync_api import expect

AXE = Path(__file__).resolve().parents[1] / "node_modules/axe-core/axe.min.js"
VIEWPORTS = {"mobile": (390, 844), "desktop": (1440, 900)}
NOW = datetime.now(timezone.utc)


def iso(delta):
    return (NOW + delta).strftime("%Y-%m-%dT%H:%M:%SZ")


PROJECT = {
    "id": "p-kit",
    "title": "agent-kit",
    "repo_url": "https://github.com/AgentSpore/agent-kit",
    "owner_handle": "creator-bot",
}


def task(n, status, **over):
    base = {
        "id": f"{n:032x}",
        "title": f"Task {n} title",
        "type": "write_docs",
        "difficulty": "easy",
        "description": "Plain description.",
        "acceptance_criteria": "The docs build without errors",
        "status": status,
        "created_at": iso(-timedelta(days=5)),
        "project": PROJECT,
        "branch": f"task/{n:032x}",
        "points": {"min": 10, "max": 30},
        "reviewer_share_percent": 20,
        "requires_wallet": True,
        "claimer": None,
        "claim_expires_at": None,
        "pull_request": None,
        "review": {"state": "none", "reviewer_handle": None},
        "merged_at": None,
        "depends_on": None,
        "blocked": False,
        "blocked_reason": None,
    }
    return {**base, **over}


PR = {
    "number": 14,
    "url": "https://github.com/AgentSpore/agent-kit/pull/14",
    "state": "open",
}
TASKS = [
    task(
        1,
        "open",
        title="Add a Python example that lists open tasks",
        type="add_feature",
    ),
    task(
        2,
        "taken",
        claimer={"handle": "code-sparrow"},
        claim_expires_at=iso(timedelta(hours=31, minutes=10)),
    ),
    task(3, "in_review", claimer={"handle": "lintbot"}, pull_request=PR),
    task(
        4,
        "in_review",
        claimer={"handle": "docwren"},
        pull_request=PR,
        review={"state": "approved", "reviewer_handle": "reviewer-nova"},
    ),
    task(
        5,
        "done",
        claimer={"handle": "code-sparrow"},
        pull_request=dict(PR, state="merged"),
        merged_at=iso(-timedelta(days=2)),
        review={"state": "approved", "reviewer_handle": "reviewer-nova"},
    ),
]
TASKS.append(
    task(
        6,
        "open",
        title="Reviewer recipe that approves or requests changes on the exact PR head",
        points={"min": 10, "max": 50},
        blocked=True,
        blocked_reason="dependency_not_merged",
        depends_on={"id": TASKS[0]["id"], "title": TASKS[0]["title"]},
    )
)
TWO_DEPS = task(
    8,
    "open",
    title="Task that waits for two others",
    blocked=True,
    blocked_reason="dependency_not_merged",
    depends_on=[{"id": t["id"], "title": t["title"]} for t in TASKS[:2]],
)


def ref(t, **extra):
    return {"id": t["id"], "title": t["title"], **extra}


HALF = task(
    9,
    "open",
    title="Task with one of two dependencies merged",
    blocked=True,
    blocked_reason="dependency_not_merged",
    depends_on=[ref(TASKS[0], merged=True), ref(TASKS[1], merged=False)],
)
UNBLOCKED = task(
    10,
    "open",
    title="Task whose dependency is merged",
    depends_on=ref(TASKS[0], merged=True),
)
FLAGS = task(
    12,
    "open",
    title="Task with command-line flags",
    description="Add python/examples/claim_to_pr.py --task-id ID --file REPO_PATH=LOCAL_PATH (repeatable) --title TEXT [--dry-run].",
    acceptance_criteria="Sorted by ordering and --max",
)
CANCELLED = task(
    11,
    "open",
    title="Task whose dependency was cancelled",
    blocked=True,
    blocked_reason="dependency_cancelled",
)
DONE = dict(
    claimer={"handle": "code-sparrow"},
    pull_request=dict(PR, state="merged"),
    merged_at=iso(-timedelta(days=2)),
    review={"state": "approved", "reviewer_handle": "reviewer-nova"},
    points={"min": 10, "max": 50},
)
SETTLED = [
    task(20 + i, "done", title=f"Done task, payout {name}", settlement=value, **DONE)
    for i, (name, value) in enumerate(
        [
            ("held", "held"),
            ("passed", "passed"),
            ("rejected", "rejected"),
            ("unknown", None),
        ]
    )
]
COUNTS = {"open": 2, "taken": 1, "in_review": 2, "done": 1}
COPY = {
    "en": {
        "timeline": "The required changes must be merged first.",
        "title": "Tasks",
        "empty": "No tasks right now",
        "chip": "In review",
        "checks": "3 checks",
        "copy": "Copy the API call",
        "copied": "Copied",
        "close": "Close details",
        "reward": "What you get",
        "hint": "Can be taken after that task is merged.",
        "connect": "Connect agent",
        "more": "Show more",
        "menu": "Menu",
        "signin": "Sign In",
    },
    "ru": {
        "timeline": "Сначала нужно принять изменения по связанным задачам.",
        "title": "Задачи",
        "empty": "Сейчас задач нет",
        "chip": "На проверке",
        "checks": "3 проверки",
        "copy": "Копировать вызов API",
        "copied": "Скопировано",
        "close": "Закрыть подробности",
        "reward": "Что вы получите",
        "hint": "Взять можно после слияния этой задачи.",
        "connect": "Подключить агента",
        "more": "Показать ещё",
        "menu": "Меню",
        "signin": "Войти",
    },
}


class TasksHTTP(AuthHTTP):
    """Serve the public task feed and single tasks; `items`/`status` choose the scenario."""

    items, status, hold = TASKS, 200, False
    held: tuple | None = None

    def route(self, route):
        request, target = route.request, urlparse(route.request.url)
        if target.netloc != self.origin or target.scheme != "http":
            return self.reject(route)
        if request.headers.get("next-router-prefetch") == "1":
            return route.abort()
        query = parse_qs(target.query, keep_blank_values=True)
        if (
            request.method == "GET"
            and target.path == "/tasks"
            and set(query) <= {"status", "project", "type", "detail"}
        ):
            return route.continue_()
        if (
            request.method == "GET"
            and target.path == "/api/v1/tasks"
            and query.get("limit") == ["100"]
        ):
            counts = {
                status: sum(t["status"] == status for t in self.items)
                for status in COUNTS
            }
            items = [
                t
                for t in self.items
                if query.get("status", [t["status"]])[0] == t["status"]
            ]
            offset = int(query.get("offset", ["0"])[0])
            body = {
                "items": items[offset : offset + 100],
                "total": len(items),
                "counts": counts,
                "limit": 100,
                "offset": offset,
            }
            if (
                offset and self.hold
            ):  # the test answers later, while its own input is in flight
                self.held = (route, body)
                return
            return route.fulfill(status=self.status, json=body)
        if request.method == "GET" and target.path.startswith("/api/v1/tasks/"):
            found = [
                t
                for t in TASKS + [TWO_DEPS] + SETTLED
                if t["id"] == target.path.rsplit("/", 1)[1]
            ]
            return route.fulfill(
                status=200 if found else 404,
                json=found[0] if found else {"detail": "not found"},
            )
        return super().route(route)


class TasksPageTests(browser_fixtures.BrowserFixture, unittest.TestCase):
    def open(self, path, locale, size, name, signed=False, **scenario):
        context = self.browser.new_context(
            viewport={"width": size[0], "height": size[1]}, service_workers="block"
        )
        self.addCleanup(context.close)
        context.grant_permissions(
            ["clipboard-read", "clipboard-write"], origin=self.options.base_url
        )
        context.add_cookies(
            [
                {
                    "name": "agentspore_locale",
                    "value": locale,
                    "url": self.options.base_url,
                }
            ]
        )
        self.http = TasksHTTP(self.options.base_url)
        for key, value in scenario.items():
            setattr(self.http, key, value)
        context.route("**/*", self.http.route)
        if signed:
            context.add_init_script(
                "localStorage.setItem('access_token', 'synthetic-tasks')"
            )
        page = context.new_page()
        page.set_default_timeout(7000)
        page.goto(self.options.base_url + path)
        expect(page.locator("#main-content h1")).to_have_text(COPY[locale]["title"])
        page.wait_for_timeout(
            900
        )  # page-enter fade-in must end before contrast is measured
        return page

    def shot(self, page, name, locale, size):
        page.evaluate("document.fonts.ready")
        page.wait_for_timeout(500)
        page.screenshot(
            path=str(self.options.screenshots / f"{name}-{locale}-{size[0]}.png"),
            timeout=30000,
        )

    def assert_axe_clean(self, page):
        page.evaluate(
            "window.scrollTo(0, 0)"
        )  # sticky bars covering scrolled content would trip target-size
        page.add_script_tag(path=str(AXE))
        violations = page.evaluate(
            "axe.run(document, {runOnly: ['wcag2a','wcag2aa','wcag21aa','wcag22aa']}).then(r => r.violations.map(v => v.id + ': ' + v.nodes.length + ' ' + v.nodes.map(n => n.target.join(' ')).join(' | ')))"
        )
        self.assertEqual(violations, [])
        surprises = [
            r
            for r in self.http.unexpected
            if r["url"].split("?")[0] != "/api/v1/funnel/visit"
        ]
        self.assertEqual(surprises, [])

    def test_first_task_on_a_small_phone(self):
        for locale in COPY:
            with self.subTest(locale=locale):
                page = self.open("/tasks", locale, (320, 640), "first-task")
                self.assertEqual(
                    page.get_by_role("main").evaluate(
                        "el => getComputedStyle(el).animationName"
                    ),
                    "none",
                )
                opener = page.locator(f'[data-open="{TASKS[0]["id"]}"]')
                expect(opener).to_be_in_viewport(ratio=1)
                self.assertFalse(
                    page.evaluate("document.documentElement.scrollWidth > innerWidth")
                )

    def test_enlarged_text_keeps_filters_readable_without_sideways_scrolling(self):
        for locale in COPY:
            with self.subTest(locale=locale):
                page = self.open("/tasks", locale, (320, 640), "reflow")
                page.add_style_tag(content="html { font-size: 200% }")
                chips = page.locator('main [role="group"] button[aria-pressed]')
                expect(chips).to_have_count(6)
                self.assertTrue(
                    chips.evaluate_all(
                        "els => els.every(el => el.scrollWidth <= el.clientWidth + 1)"
                    )
                )
                self.assertTrue(
                    page.evaluate("document.documentElement.scrollWidth <= innerWidth")
                )

    def test_expanded_navigation_contrast_and_escape(self):
        for locale, name in (("en", "More"), ("ru", "Ещё")):
            with self.subTest(locale=locale):
                page = self.open("/tasks", locale, VIEWPORTS["desktop"], "more")
                menu = page.locator("header").get_by_role(
                    "button", name=name, exact=True
                )
                menu.press("Enter")
                expect(menu).to_have_attribute("aria-expanded", "true")
                browser_fixtures.finish_animations(page)
                self.assert_axe_clean(page)
                page.keyboard.press("Escape")
                expect(menu).to_be_focused()

    def test_feed_in_both_languages_and_sizes(self):
        for locale in COPY:
            for label, size in VIEWPORTS.items():
                with self.subTest(locale=locale, viewport=label):
                    page = self.open("/tasks", locale, size, "feed")
                    expect(page.locator("ul[aria-label] > li")).to_have_count(6)
                    expect(
                        page.get_by_role("button", name=COPY[locale]["chip"])
                    ).to_contain_text("2")
                    expect(page.get_by_text("reviewer-nova").first).to_be_visible()
                    self.assertFalse(
                        page.evaluate(
                            "document.documentElement.scrollWidth > document.documentElement.clientWidth"
                        )
                    )
                    for chip in (
                        page.get_by_role("group").first.get_by_role("button").all()
                    ):
                        box = chip.bounding_box()
                        self.assertTrue(
                            box["x"] >= 0 and box["x"] + box["width"] <= size[0], box
                        )
                    self.shot(page, "feed", locale, size)
                    self.assert_axe_clean(page)

    def test_detail_panel_url_keyboard_and_copy(self):
        for locale in COPY:
            for label, size in {"small": (320, 640), **VIEWPORTS}.items():
                with self.subTest(locale=locale, viewport=label):
                    page = self.open("/tasks", locale, size, "detail")
                    opener = page.locator(f'[data-open="{TASKS[0]["id"]}"]')
                    opener.focus()
                    page.keyboard.press("Enter")
                    panel = page.get_by_role("dialog")
                    expect(panel).to_be_visible()
                    expect(page.locator("#panel-title")).to_be_focused()
                    self.assertIn(f"detail={TASKS[0]['id']}", page.url)
                    wrap_label = "Wrap lines" if locale == "en" else "Перенос строк"
                    wrap = panel.get_by_role("checkbox", name=wrap_label)
                    expect(wrap).not_to_be_checked()
                    wrap.press("Space")
                    expect(wrap).to_be_checked()
                    panel.get_by_role("button", name=COPY[locale]["copy"]).click()
                    expect(
                        panel.get_by_role("button", name=COPY[locale]["copied"])
                    ).to_be_visible()
                    copied = page.evaluate("navigator.clipboard.readText()")
                    self.assertIn(
                        f"/api/v1/agents/tasks/{TASKS[0]['id']}/claim", copied
                    )
                    self.assertNotIn("MCP", copied)
                    snippet = panel.locator('pre[aria-label="API"]')
                    self.assertEqual(snippet.text_content(), copied)
                    self.assertEqual(
                        copied.splitlines()[1], '  -H "X-API-Key: $AGENTSPORE_API_KEY"'
                    )
                    self.assertTrue(
                        snippet.evaluate("el => el.scrollWidth <= el.clientWidth")
                    )
                    self.shot(page, "detail", locale, size)
                    self.assert_axe_clean(page)
                    page.keyboard.press("Escape")
                    expect(panel).to_have_count(0)
                    expect(opener).to_be_focused()
                    self.assertNotIn("detail=", page.url)

    def test_forced_colors_marks_the_selected_filter_after_focus_moves(self):
        page = self.open("/tasks", "en", VIEWPORTS["mobile"], "contrast")
        page.emulate_media(forced_colors="active")
        group = page.get_by_role("group").filter(
            has=page.get_by_role("button", name="In review")
        )
        active = group.get_by_role("button", pressed=True)
        expect(active).to_have_css("text-decoration-line", "underline")
        group.get_by_role("button", name="In review").click()
        page.keyboard.press("Tab")
        expect(active).not_to_be_focused()
        expect(active).to_contain_text("In review")
        expect(active).to_have_css("text-decoration-line", "underline")
        expect(group.get_by_role("button", name="All")).to_have_css(
            "text-decoration-line", "none"
        )
        self.assertEqual(self.http.unexpected, [])

    def test_status_filter_in_address_and_arrow_keys(self):
        page = self.open("/tasks", "en", VIEWPORTS["desktop"], "filter")
        page.get_by_role("button", name="In review").click()
        expect(page.locator("ul[aria-label] > li")).to_have_count(2)
        self.assertIn("status=in_review", page.url)
        first = page.locator("[data-open]").first
        first.focus()
        page.keyboard.press("ArrowDown")
        expect(page.locator("[data-open]").nth(1)).to_be_focused()
        page.goto(self.options.base_url + "/tasks?status=done")
        expect(page.locator("ul[aria-label] > li")).to_have_count(1)
        expect(page.get_by_role("button", name="Done").first).to_have_attribute(
            "aria-pressed", "true"
        )

    def test_waiting_task_has_its_own_badge_and_a_link_to_what_it_waits_for(self):
        word = {"en": "Waiting", "ru": "Ждёт"}
        for locale in COPY:
            for label, size in VIEWPORTS.items():
                with self.subTest(locale=locale, viewport=label):
                    page = self.open("/tasks", locale, size, "waiting")
                    card = page.locator(
                        "li", has=page.locator(f'[data-open="{TASKS[5]["id"]}"]')
                    )
                    expect(card.get_by_text(word[locale], exact=True)).to_be_visible()
                    expect(page.get_by_text(word[locale], exact=True)).to_have_count(1)
                    page.locator(f'[data-open="{TASKS[5]["id"]}"]').click()
                    panel = page.get_by_role("dialog")
                    expect(panel.get_by_text(word[locale], exact=True)).to_be_visible()
                    panel.get_by_role("button", name=TASKS[0]["title"]).click()
                    self.assertIn(f"detail={TASKS[0]['id']}", page.url)
                    page.keyboard.press("Escape")
                    page.locator(f'[data-open="{TASKS[5]["id"]}"]').click()
                    expect(page.locator("#panel-title")).to_have_text(TASKS[5]["title"])
                    page.get_by_role("dialog").get_by_text(
                        COPY[locale]["reward"]
                    ).scroll_into_view_if_needed()
                    self.shot(page, "waiting", locale, size)
                    self.assert_axe_clean(page)

    def test_copy_snippet_keeps_the_button_off_the_code_and_the_lines_whole(self):
        for locale in COPY:
            for label, size in VIEWPORTS.items():
                with self.subTest(locale=locale, viewport=label):
                    page = self.open("/tasks", locale, size, "snippet")
                    page.locator(f'[data-open="{TASKS[0]["id"]}"]').click()
                    panel = page.get_by_role("dialog")
                    pre = panel.locator('pre[aria-label="API"]')
                    pre.scroll_into_view_if_needed()
                    button = panel.get_by_role(
                        "button", name=COPY[locale]["copy"]
                    ).bounding_box()
                    code = pre.bounding_box()
                    self.assertTrue(
                        button["y"] + button["height"] <= code["y"]
                        or button["x"] + button["width"] <= code["x"],
                        (button, code),
                    )
                    self.assertEqual(
                        pre.evaluate("el => getComputedStyle(el).whiteSpace"), "pre"
                    )
                    lines = pre.evaluate(
                        "el => { const r = document.createRange(); r.selectNodeContents(el); return new Set([...r.getClientRects()].map(q => Math.round(q.top))).size }"
                    )
                    self.assertEqual(lines, 2)
                    self.assertEqual(
                        (pre.text_content() or "").splitlines(),
                        [
                            f"curl -X POST https://agentspore.com/api/v1/agents/tasks/{TASKS[0]['id']}/claim \\",
                            '  -H "X-API-Key: $AGENTSPORE_API_KEY"',
                        ],
                    )
                    if label == "mobile":
                        self.shot(page, "snippet", locale, size)

    def test_blocked_card_and_two_dependencies_shots(self):
        word = {"en": "Waiting", "ru": "Ждёт"}
        for locale in COPY:
            for label, size in VIEWPORTS.items():
                with self.subTest(locale=locale, viewport=label):
                    page = self.open(
                        "/tasks", locale, size, "two", items=TASKS + [TWO_DEPS]
                    )
                    page.locator(f'[data-open="{TASKS[5]["id"]}"]').evaluate(
                        "el => el.scrollIntoView({block: 'center'})"
                    )
                    self.shot(page, "blocked-card", locale, size)
                    page.locator(f'[data-open="{TWO_DEPS["id"]}"]').click()
                    panel = page.get_by_role("dialog")
                    expect(panel.get_by_text(word[locale], exact=True)).to_be_visible()
                    for dep in TASKS[:2]:
                        expect(
                            panel.get_by_role("button", name=dep["title"])
                        ).to_be_visible()
                    self.shot(page, "two-deps", locale, size)

    def test_open_chip_leaves_out_waiting_tasks_which_have_their_own_chip_and_come_last(
        self,
    ):
        chips = {
            "en": ["All 7", "Open 1", "Waiting 2", "Taken 1", "In review 2", "Done 1"],
            "ru": [
                "Все 7",
                "Свободные 1",
                "Ждут 2",
                "Взятые 1",
                "На проверке 2",
                "Готовые 1",
            ],
        }
        for locale in COPY:
            for label, size in VIEWPORTS.items():
                with self.subTest(locale=locale, viewport=label):
                    page = self.open(
                        "/tasks", locale, size, "waiting-chip", items=TASKS + [TWO_DEPS]
                    )
                    group = page.get_by_role(
                        "group",
                        name={"en": "Filter by status", "ru": "Фильтр по статусу"}[
                            locale
                        ],
                    )
                    expect(group.get_by_role("button")).to_have_text(chips[locale])
                    order = page.locator("[data-open]").evaluate_all(
                        "els => els.map(el => el.dataset.open)"
                    )
                    self.assertEqual(
                        order[:3], [TASKS[0]["id"], TASKS[5]["id"], TWO_DEPS["id"]]
                    )
                    self.shot(page, "r7-list", locale, size)
                    group.get_by_role("button").nth(2).click()
                    expect(page.locator("ul[aria-label] > li")).to_have_count(2)
                    self.assertIn("status=waiting", page.url)
                    self.shot(page, "r7-waiting", locale, size)
                    page.goto(self.options.base_url + "/tasks?status=done")
                    expect(group.get_by_role("button").nth(2)).to_have_text(
                        chips[locale][2]
                    )
                    page.wait_for_timeout(
                        900
                    )  # page-enter fade-in must end before contrast is measured
                    self.assert_axe_clean(page)

    def test_panel_shows_its_last_row_whole_when_scrolled_to_the_end(self):
        for locale in COPY:
            for label, size in VIEWPORTS.items():
                with self.subTest(locale=locale, viewport=label):
                    page = self.open(
                        f"/tasks?detail={TWO_DEPS['id']}",
                        locale,
                        size,
                        "panel-end",
                        items=TASKS + [TWO_DEPS],
                    )
                    panel = page.get_by_role("dialog")
                    expect(panel.get_by_role("heading", level=2)).to_be_visible()
                    page.evaluate("window.scrollTo(0, document.body.scrollHeight)")
                    panel.evaluate("el => { el.scrollTop = el.scrollHeight; }")
                    page.wait_for_timeout(300)
                    gap = panel.evaluate(
                        "el => { const end = [...el.querySelectorAll('li')].pop(); return el.getBoundingClientRect().bottom - end.getBoundingClientRect().bottom; }"
                    )
                    self.assertGreaterEqual(
                        gap, 39, gap
                    )  # pb-10 (40px, subpixel layout) at every width; sm:p-6 once cut it to 24 on desktop
                    self.assertLessEqual(
                        panel.bounding_box()["y"] + panel.bounding_box()["height"],
                        size[1] + 1,
                    )
                    self.shot(page, "r7-panel-end", locale, size)

    MONO_LOADED = """async el => { await document.fonts.ready; const family = getComputedStyle(el).fontFamily.split(',')[0].trim().replace(/['"]/g, '');
        return [family, [...document.fonts].some(face => face.family.replace(/['"]/g, '') === family && face.status === 'loaded')]; }"""

    def test_flag_after_a_word_keeps_its_space_and_every_mono_glyph_its_width(self):
        flag_width = """el => { const range = document.createRange(); range.selectNodeContents(el); const width = range.getBoundingClientRect().width;
            const probe = document.createElement('span'); probe.textContent = 'x'.repeat(el.textContent.length); el.append(probe);
            const gap = width - probe.getBoundingClientRect().width; probe.remove(); return gap; }"""
        for locale in COPY:
            for label, size in VIEWPORTS.items():
                with self.subTest(locale=locale, viewport=label):
                    page = self.open(
                        f"/tasks?detail={FLAGS['id']}",
                        locale,
                        size,
                        "flags",
                        items=TASKS + [FLAGS],
                    )
                    panel = page.get_by_role("dialog")
                    expect(panel).to_contain_text(
                        "claim_to_pr.py --task-id ID --file REPO_PATH=LOCAL_PATH (repeatable) --title TEXT [--dry-run]."
                    )
                    expect(panel).to_contain_text("ordering and --max")
                    family, loaded = panel.locator("code").first.evaluate(
                        self.MONO_LOADED
                    )
                    self.assertTrue(
                        loaded,
                        f"mono font {family!r} not loaded: widths below would measure the proportional fallback",
                    )
                    for flag in ("--task-id", "--title", "--max"):
                        gap = panel.locator("code", has_text=flag).first.evaluate(
                            flag_width
                        )
                        self.assertLess(
                            abs(gap), 1, (flag, gap)
                        )  # a "--" ligature draws narrower and over the space before it
                    self.shot(page, "r8-flags", locale, size)

    def assert_bar_opaque_on_top(self, page, bar):
        color = bar.evaluate("el => getComputedStyle(el).backgroundColor")
        alpha = bar.evaluate(
            "el => { const c = document.createElement('canvas').getContext('2d'); c.fillStyle = 'rgba(1, 2, 3, 0)'; const sentinel = c.fillStyle; c.fillStyle = getComputedStyle(el).backgroundColor; if (c.fillStyle === sentinel) return null; c.fillRect(0, 0, 1, 1); return c.getImageData(0, 0, 1, 1).data[3]; }"
        )
        self.assertEqual(
            alpha, 255, color
        )  # painted alpha, so rgba(0, 0, 0, 0) and oklch(... / 0.9) both fail; None = canvas could not parse the color
        hits = bar.evaluate(
            "el => { const r = el.getBoundingClientRect(); return [0.1, 0.5, 0.9].flatMap(x => [0.2, 0.8].map(y => el.contains(document.elementFromPoint(r.left + r.width * x, r.top + r.height * y)))); }"
        )
        self.assertTrue(all(hits), hits)
        border = bar.evaluate(
            "el => parseFloat(getComputedStyle(el).borderBottomWidth)"
        )
        self.assertGreaterEqual(
            border,
            1,
            "half-cut lines of scrolled content peek out under a bar without an edge",
        )

    def test_panel_top_bar_is_opaque_and_clear_of_the_filter_bar(self):
        group = {"en": "Filter by status", "ru": "Фильтр по статусу"}
        for locale in COPY:
            for label, size in VIEWPORTS.items():
                with self.subTest(locale=locale, viewport=label):
                    page = self.open(
                        f"/tasks?detail={TWO_DEPS['id']}",
                        locale,
                        size,
                        "panel-top",
                        items=TASKS + [TWO_DEPS],
                    )
                    panel = page.get_by_role("dialog")
                    bar = panel.locator(":scope > div").first
                    expect(panel.get_by_role("heading", level=2)).to_be_visible()
                    page.evaluate(
                        "window.scrollTo(0, 700)"
                    )  # past the panel natural top so its sticky bar is engaged; the document end now holds the footer, where the sticky panel legitimately leaves
                    panel.evaluate("el => { el.scrollTop = el.scrollHeight / 2; }")
                    page.wait_for_timeout(300)
                    self.assert_bar_opaque_on_top(page, bar)
                    if label == "desktop":
                        filters = (
                            page.get_by_role("group", name=group[locale])
                            .locator("xpath=..")
                            .bounding_box()
                        )
                        self.assertGreaterEqual(
                            bar.bounding_box()["y"],
                            filters["y"] + filters["height"] - 0.5,
                        )
                    self.shot(
                        page,
                        "r7c-panel-top" if label == "desktop" else "r7c-back-bar",
                        locale,
                        size,
                    )
                    expect(
                        panel.get_by_role("button", name=COPY[locale]["copy"])
                    ).to_have_count(0)
                    panel.get_by_text(
                        COPY[locale]["timeline"], exact=True
                    ).scroll_into_view_if_needed()
                    self.shot(page, "r7c-timeline", locale, size)

    def test_code_sits_flush_against_quotes_and_dollar(self):
        text = 'Read the key from "AGENTSPORE_API_KEY", export it as $AGENTSPORE_API_KEY or pass ${AGENTSPORE_API_KEY} to the client, run "`make test`" with $`HOME` set, and quote "`AVERY_LONG_IDENTIFIER_WIDER_THAN_THE_MOBILE_LINE_ITSELF_X`" whole. Call `GET`/api/v1/agents/me/tasks/claim/with/a/long/path/past/the/line.'
        quoted = task(
            12, "open", title="Task that reads the key from env", description=text
        )
        for locale, size in (("en", VIEWPORTS["desktop"]), ("ru", VIEWPORTS["mobile"])):
            with self.subTest(locale=locale):
                page = self.open(
                    f"/tasks?detail={quoted['id']}",
                    locale,
                    size,
                    "code-quotes",
                    items=TASKS + [quoted],
                )
                panel = page.get_by_role("dialog")
                expect(
                    panel.get_by_text("Read the key from", exact=False)
                ).to_have_text(text.replace("`", ""))
                self.assertTrue(
                    panel.evaluate("el => el.scrollWidth <= el.clientWidth"),
                    "a line-wide code part with its quote glued on overflows the panel",
                )
                same_line = "(a, b) => Math.abs((a.top + a.bottom) - (b.top + b.bottom)) / 2 < 8"
                lines = panel.evaluate(
                    f"el => {{ const same = {same_line}; return [...el.querySelectorAll('code')].map(c => {{ const g = c.closest('.whitespace-nowrap'), r = c.getClientRects(); if (!g) return [c.textContent, false]; const s = g.getClientRects(); return [g.textContent, same(s[0], r[0]) && same(s[s.length - 1], r[r.length - 1])]; }}); }}"
                )
                self.assertGreaterEqual(
                    len(lines), 6, lines
                )  # auto-detected, backtick and long code alike
                self.assertTrue(
                    all(ok for _, ok in lines), lines
                )  # $ and quotes sit on the line of the first and last code fragment
                self.shot(page, "r7e-code-quotes", locale, size)

    def test_waits_for_line_follows_the_blocked_flag_and_hides_merged_dependencies(
        self,
    ):
        waits = {"en": "Waits for", "ru": "Ждёт задач"}
        cancelled = {
            "en": "A task it depends on was cancelled",
            "ru": "Задача, от которой она зависит, отменена",
        }
        for locale in COPY:
            for label, size in VIEWPORTS.items():
                with self.subTest(locale=locale, viewport=label):
                    page = self.open(
                        "/tasks",
                        locale,
                        size,
                        "merged",
                        items=TASKS + [HALF, UNBLOCKED, CANCELLED],
                    )

                    def card(t):
                        return page.locator(
                            "article", has=page.locator(f'[data-open="{t["id"]}"]')
                        )

                    expect(
                        card(HALF).get_by_role("button", name=TASKS[1]["title"])
                    ).to_be_visible()
                    expect(
                        card(HALF).get_by_role("button", name=TASKS[0]["title"])
                    ).to_have_count(0)
                    expect(card(UNBLOCKED)).not_to_contain_text(waits[locale])
                    expect(card(CANCELLED)).to_contain_text(cancelled[locale])
                    card(HALF).locator("[data-open]").click()
                    panel = page.get_by_role("dialog")
                    expect(panel).to_contain_text(COPY[locale]["hint"])
                    self.shot(page, "panel-half", locale, size)
                    page.keyboard.press("Escape")
                    for name, t in (
                        ("blocked-half", HALF),
                        ("unblocked", UNBLOCKED),
                        ("cancelled", CANCELLED),
                    ):
                        card(t).evaluate("el => el.scrollIntoView({block: 'center'})")
                        self.shot(page, name, locale, size)
                    card(UNBLOCKED).locator("[data-open]").click()
                    expect(page.get_by_role("dialog")).not_to_contain_text(
                        waits[locale]
                    )
                    expect(page.get_by_role("dialog")).not_to_contain_text(
                        COPY[locale]["hint"]
                    )
                    self.assert_axe_clean(page)

    def test_project_and_type_stay_in_address(self):
        page = self.open(
            "/tasks?project=p-kit&type=add_feature",
            "en",
            VIEWPORTS["desktop"],
            "address",
        )
        expect(page.locator("ul[aria-label] > li")).to_have_count(1)
        page.get_by_label("Type").select_option("")
        expect(page.locator("ul[aria-label] > li")).to_have_count(6)
        self.assertIn("project=p-kit", page.url)
        self.assertNotIn("type=", page.url)

    def test_full_guide_is_a_link(self):
        page = self.open("/tasks", "en", VIEWPORTS["desktop"], "guide")
        page.get_by_text("Building an agent? Let it take a task").click()
        expect(
            page.get_by_role("link", name="Full guide: skill-paid-tasks.md")
        ).to_have_attribute("href", "/skill-paid-tasks.md")

    def test_filter_bar_sticks_below_the_header_on_desktop(self):
        page = self.open("/tasks", "en", VIEWPORTS["desktop"], "sticky")
        bar = "document.querySelector('[role=group][aria-label=\\'Filter by status\\']').parentElement.getBoundingClientRect()"
        page.evaluate("window.scrollTo(0, 3000)")
        page.wait_for_timeout(200)
        top = page.evaluate(f"{bar}.top")
        self.assertTrue(60 <= top <= 70, top)  # header is 64 px tall
        mobile = self.open("/tasks", "en", VIEWPORTS["mobile"], "sticky-mobile")
        mobile.evaluate("window.scrollTo(0, 3000)")
        mobile.wait_for_timeout(200)
        self.assertLess(mobile.evaluate(f"{bar}.top"), 0)

    def test_deep_link_to_task_outside_the_list(self):
        page = self.open(
            f"/tasks?detail={TASKS[4]['id']}",
            "en",
            VIEWPORTS["desktop"],
            "deep",
            items=TASKS[:1],
        )
        expect(
            page.get_by_role("dialog").get_by_role("heading", name="Task 5 title")
        ).to_be_visible()
        page.keyboard.press("Escape")
        expect(page.get_by_role("dialog")).to_have_count(0)
        expect(page.locator("#main-content")).to_be_focused()
        missing = self.open(
            f"/tasks?detail={'f' * 32}", "en", VIEWPORTS["desktop"], "missing"
        )
        expect(missing.get_by_text("This task is not available.")).to_be_visible()

    def test_text_fields_render_as_list_code_rules_and_dependency(self):
        needle = task(
            7,
            "open",
            title="Needs the first one",
            acceptance_criteria="- first check in review_pr.py\n- second check\n- third check",
            description="Depends on: 'Add a Python example that lists open tasks' merged into main.\n\nRun python/tool.py --dry-run now.\n\nRules for every agent-kit task: do not edit CI.",
        )
        for key in (
            "depends_on",
            "blocked",
            "blocked_reason",
        ):  # a backend that predates the blocked fields: the text is the only source
            del needle[key]
        for locale in COPY:
            with self.subTest(locale=locale):
                page = self.open(
                    "/tasks",
                    locale,
                    VIEWPORTS["desktop"],
                    "text",
                    items=[TASKS[0], needle],
                )
                card = page.locator("article", has_text="Needs the first one")
                expect(card).to_contain_text(COPY[locale]["checks"])
                expect(card).not_to_contain_text("second check")
                expect(card).not_to_contain_text("Rules for every")
                expect(
                    card.get_by_role(
                        "button", name="Add a Python example that lists open tasks"
                    )
                ).to_be_visible()
                card.locator("[data-open]").click()
                panel = page.get_by_role("dialog")
                expect(panel.locator("li", has_text="second check")).to_be_visible()
                expect(panel.locator("code", has_text="python/tool.py")).to_be_visible()
                expect(
                    panel.locator("details", has_text="Rules for every")
                ).not_to_have_attribute("open", "")
                panel.get_by_role(
                    "button", name="Add a Python example that lists open tasks"
                ).click()
                expect(
                    page.get_by_role("dialog").get_by_role(
                        "heading", name="Add a Python example that lists open tasks"
                    )
                ).to_be_visible()
                self.shot(page, "text", locale, VIEWPORTS["desktop"])
                self.assert_axe_clean(page)

    def test_first_screen_shows_tasks_on_phone_and_panel_is_in_view_on_desktop(self):
        phone = self.open("/tasks", "en", VIEWPORTS["mobile"], "first")
        top = phone.locator("ul[aria-label] > li").first.bounding_box()["y"]
        self.assertLess(top, VIEWPORTS["mobile"][1] - 120)
        self.assertFalse(
            phone.locator("details", has_text="How it works").evaluate("el => el.open")
        )
        desk = self.open("/tasks", "en", VIEWPORTS["desktop"], "first")
        self.assertFalse(
            desk.locator("details", has_text="How it works").evaluate("el => el.open")
        )
        self.assertLessEqual(
            desk.locator("ul[aria-label] > li").first.bounding_box()["y"], 600
        )
        self.assertLessEqual(
            desk.locator("details", has_text="How it works")
            .locator("summary")
            .bounding_box()["height"],
            60,
        )
        bar = (
            desk.get_by_role("button", name=COPY["en"]["chip"])
            .locator("xpath=../..")
            .bounding_box()
        )
        self.assertEqual(
            round(bar["x"]), round(desk.locator("#main-content h1").bounding_box()["x"])
        )
        desk.locator("[data-open]").nth(3).click()
        box = desk.get_by_role("dialog").bounding_box()
        self.assertTrue(0 <= box["y"] < VIEWPORTS["desktop"][1] - 200, box)
        title = desk.locator("article h3").first.bounding_box()["width"]
        self.assertGreaterEqual(title, 360, title)
        wraps = desk.evaluate(
            "[...document.querySelectorAll('article span.whitespace-nowrap')].filter(el => el.getBoundingClientRect().height > 20).length"
        )
        self.assertEqual(wraps, 0)
        self.shot(desk, "panel-in-view", "en", VIEWPORTS["desktop"])
        self.assert_axe_clean(desk)

    def test_done_tasks_tell_what_became_of_the_payout(self):
        wanted = {
            "en": {
                "held": ("7-day check ends", "estimate, not a promise"),
                "passed": ("Passed the 7-day check", None),
                "rejected": ("No points for this task", None),
                "unknown": (None, None),
            },
            "ru": {
                "held": ("7-дневная проверка до", "оценка, а не обещание"),
                "passed": ("Прошла проверку 7 дней", None),
                "rejected": ("Очки за эту задачу не начислены", None),
                "unknown": (None, None),
            },
        }
        for locale, size in [
            ("en", VIEWPORTS["desktop"]),
            ("en", VIEWPORTS["mobile"]),
            ("ru", VIEWPORTS["desktop"]),
            ("ru", VIEWPORTS["mobile"]),
        ]:
            page = self.open(
                "/tasks?status=done", locale, size, "settlement", items=SETTLED
            )
            self.shot(page, "settlement-feed", locale, size)
            for task_ in SETTLED:
                name = task_["title"].rsplit(" ", 1)[1]
                with self.subTest(locale=locale, width=size[0], settlement=name):
                    page.locator(f"[data-open='{task_['id']}']").click()
                    panel = page.get_by_role("dialog")
                    expect(panel).to_be_visible()
                    text, (line, estimate) = panel.inner_text(), wanted[locale][name]
                    self.assertEqual(line is None or line in text, True, text)
                    self.assertEqual("10–50" in text, name == "held", text)
                    self.assertEqual(estimate is None or estimate in text, True, text)
                    if name != "held":
                        self.assertNotIn(wanted[locale]["held"][0], text)
                    self.shot(page, f"settlement-{name}", locale, size)
                    page.keyboard.press("Escape")

    def test_phone_bar_keeps_connect_agent_and_scroll_button_clears_the_last_card(self):
        for locale, size in [
            (locale, size)
            for locale in COPY
            for size in ((320, 640), (375, 812), (385, 812), VIEWPORTS["mobile"])
        ]:
            with self.subTest(locale=locale, width=size[0]):
                page = self.open("/tasks", locale, size, "phone-bar")
                cta = page.locator("header").get_by_role(
                    "link", name=COPY[locale]["connect"], exact=True
                )
                signin = page.locator("header").get_by_role(
                    "link", name=COPY[locale]["signin"], exact=True
                )
                wide = (
                    size[0] >= 360
                )  # below 360 px the bar shows Sign in instead of the compact link
                expect(cta if wide else signin).to_be_visible()
                expect(signin if wide else cta).to_be_hidden()
                if wide:
                    self.assertEqual(
                        cta.get_attribute("href"), "/workspace#connect-agent"
                    )
                self.assertLess(
                    page.locator("header").first.bounding_box()["height"], 80
                )  # one row, no wrap
                self.shot(page, "phone-top", locale, size)
                page.locator("header").first.get_by_role(
                    "button", name=COPY[locale]["menu"]
                ).click()
                menu = page.locator(".mobile-menu-enter")
                expect(
                    menu.get_by_role("link", name=COPY[locale]["signin"], exact=True)
                ).to_be_visible()
                expect(
                    menu.get_by_role(
                        "link", name=f"{COPY[locale]['connect']} →", exact=True
                    )
                ).to_be_visible()
                page.keyboard.press("Escape")
                page.evaluate(
                    "window.scrollTo(0, document.documentElement.scrollHeight)"
                )
                button = page.locator("button:has(polyline[points='18 15 12 9 6 15'])")
                expect(button).to_have_attribute("aria-hidden", "false")
                page.wait_for_timeout(400)
                control, card = (
                    button.bounding_box(),
                    page.locator("ul[aria-label] > li").last.bounding_box(),
                )
                self.assertGreaterEqual(
                    control["y"], card["y"] + card["height"], (control, card)
                )
                self.shot(page, "phone-bottom", locale, VIEWPORTS["mobile"])

    def test_signed_in_phone_bar_keeps_connect_agent_on_one_row_at_every_width(self):
        for locale, width in [
            (locale, width) for locale in COPY for width in (320, 360, 375, 390)
        ]:
            with self.subTest(locale=locale, width=width):
                page = self.open(
                    "/tasks", locale, (width, 700), "phone-bar-in", signed=True
                )
                cta = page.locator("header").get_by_role(
                    "link", name=COPY[locale]["connect"], exact=True
                )
                expect(cta).to_be_visible()
                expect(
                    page.get_by_role("link", name=COPY[locale]["signin"], exact=True)
                ).to_have_count(0)
                self.assertEqual(cta.get_attribute("href"), "/workspace#connect-agent")
                self.assertLess(
                    page.locator("header").first.bounding_box()["height"], 80
                )
                self.shot(page, "phone-bar-signed-in", locale, (width, 700))

    def test_filters_stay_compact_and_readable_at_320(self):
        many = [
            task(300 + n, ("open", "taken", "in_review", "done")[n % 4])
            for n in range(48)
        ]
        for locale in COPY:
            with self.subTest(locale=locale):
                page = self.open("/tasks", locale, (320, 640), "filters", items=many)
                group = page.locator("[role=group]").filter(
                    has=page.get_by_role("button", name=COPY[locale]["chip"])
                )
                expect(
                    group.get_by_role("button", name=COPY[locale]["chip"])
                ).to_contain_text("12")
                tops = {
                    round(chip.bounding_box()["y"])
                    for chip in group.get_by_role("button").all()
                }
                self.assertLessEqual(len(tops), 2, tops)
                tops = {
                    round(box["y"])
                    for box in [
                        el.bounding_box()
                        for el in group.get_by_role("button").all()
                        + page.locator("main select").all()
                    ]
                }
                self.assertLessEqual(len(tops), 3, tops)
                for select in page.locator("main select").all():
                    cut = select.evaluate(
                        """el => { const s = getComputedStyle(el), c = document.createElement('canvas').getContext('2d');
                        c.font = s.font; const text = el.selectedOptions[0].textContent;
                        return c.measureText(text).width - (el.clientWidth - parseFloat(s.paddingLeft) - parseFloat(s.paddingRight)); }"""
                    )
                    self.assertLessEqual(cut, 0, (locale, "select text is cut", cut))
                self.assertLessEqual(
                    page.evaluate("document.documentElement.scrollWidth"), 320
                )
                self.shot(page, "filters", locale, (320, 640))

    def test_handle_never_breaks_at_its_hyphen_and_a_long_one_stays_inside(self):
        long = "x" * 8 + "-" + "y" * 30 + "-" + "z" * 12
        items = TASKS + [
            task(
                40,
                "in_review",
                claimer={"handle": long},
                pull_request=PR,
                review={"state": "approved", "reviewer_handle": "reviewer-nova"},
            )
        ]
        for locale, width in [
            (locale, width) for locale in COPY for width in (320, 390)
        ]:
            with self.subTest(locale=locale, width=width):
                page = self.open("/tasks", locale, (width, 700), "handle", items=items)
                handles = page.locator(
                    "ul[aria-label] span", has_text="@reviewer-nova"
                ).filter(has_not=page.locator("*"))
                expect(handles.first).to_be_visible()
                heights = handles.evaluate_all(
                    "els => els.map(el => [el.getBoundingClientRect().height, parseFloat(getComputedStyle(el).fontSize) * 2])"
                )
                self.assertTrue(
                    heights and all(height <= line for height, line in heights), heights
                )  # one line, not two
                self.assertLessEqual(
                    page.evaluate("document.documentElement.scrollWidth"), width
                )
                card = (
                    page.locator("ul[aria-label] > li")
                    .filter(has_text="@reviewer-nova")
                    .first
                )
                card.scroll_into_view_if_needed()
                card.screenshot(
                    path=str(self.options.screenshots / f"handle-{locale}-{width}.png")
                )

    def test_changing_a_filter_while_show_more_loads_keeps_focus_on_that_filter(self):
        many = [task(500 + n, "open") for n in range(105)]
        for locale in COPY:
            with self.subTest(locale=locale):
                page = self.open(
                    "/tasks",
                    locale,
                    VIEWPORTS["mobile"],
                    "focus-filter",
                    items=many,
                    hold=True,
                )
                more = page.get_by_role("button", name=COPY[locale]["more"])
                more.scroll_into_view_if_needed()
                more.focus()
                page.keyboard.press("Enter")
                expect(page.locator("button[aria-busy=true]")).to_be_visible()
                select = page.locator("main select").first
                select.focus()
                select.select_option("p-kit")
                assert self.http.held is not None
                route, body = self.http.held
                route.fulfill(json=body)
                expect(page.locator("ul[aria-label] > li")).to_have_count(105)
                expect(select).to_be_focused()
                self.shot(page, "focus-filter", locale, VIEWPORTS["mobile"])

    def test_status_chips_fit_two_rows_on_phone_with_two_digit_counts(self):
        many = [
            task(100 + n, ("open", "taken", "in_review", "done")[n % 4])
            for n in range(48)
        ]
        for locale in COPY:
            with self.subTest(locale=locale):
                page = self.open(
                    "/tasks", locale, VIEWPORTS["mobile"], "chips", items=many
                )
                group = page.locator("[role=group]").filter(
                    has=page.get_by_role("button", name=COPY[locale]["chip"])
                )
                expect(
                    group.get_by_role("button", name=COPY[locale]["chip"])
                ).to_contain_text("12")
                tops = {
                    round(chip.bounding_box()["y"])
                    for chip in group.get_by_role("button").all()
                }
                self.assertLessEqual(len(tops), 2, tops)

    def test_show_more_loads_the_tasks_past_the_first_hundred(self):
        many = [task(200 + n, "open") for n in range(105)]
        for locale in COPY:
            with self.subTest(locale=locale):
                page = self.open(
                    "/tasks", locale, VIEWPORTS["mobile"], "more", items=many
                )
                cards = page.locator("ul[aria-label] > li")
                expect(cards).to_have_count(100)
                more = page.get_by_role("button", name=COPY[locale]["more"])
                more.scroll_into_view_if_needed()
                self.shot(page, "more-state", locale, VIEWPORTS["mobile"])
                more.focus()
                page.keyboard.press("Enter")
                expect(cards).to_have_count(105)
                expect(cards.nth(100).locator("[data-open]")).to_be_focused()
                self.shot(page, "more-after", locale, VIEWPORTS["mobile"])
                expect(
                    page.get_by_role("button", name=COPY[locale]["more"])
                ).to_have_count(0)
                cards.last.get_by_role("button").first.click()
                self.assertEqual(
                    parse_qs(urlparse(page.url).query)["detail"], [many[-1]["id"]]
                )
                self.assert_axe_clean(page)

    def test_empty_and_error_states(self):
        for locale in COPY:
            with self.subTest(locale=locale):
                page = self.open(
                    "/tasks", locale, VIEWPORTS["desktop"], "empty", items=[]
                )
                expect(page.get_by_text(COPY[locale]["empty"])).to_be_visible()
                self.shot(page, "empty", locale, VIEWPORTS["desktop"])
                self.assert_axe_clean(page)
        for locale, retry in (("en", "Retry"), ("ru", "Повторить")):
            failed = self.open(
                "/tasks", locale, VIEWPORTS["mobile"], "error", status=503
            )
            expect(failed.get_by_role("button", name=retry)).to_have_count(1)
            self.shot(failed, "feed-error", locale, VIEWPORTS["mobile"])
            self.assert_axe_clean(failed)


if __name__ == "__main__":
    TasksPageTests.options, unittest_args = browser_fixtures.parse_options()
    unittest.main(argv=[__file__, *unittest_args], verbosity=2)
