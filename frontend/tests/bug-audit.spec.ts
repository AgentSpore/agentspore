import { test, expect } from "@playwright/test";

/**
 * Bug audit: v1.29.1 regression checks.
 * Tests run against http://localhost:3000 (backend may be unavailable — pages
 * must not render NaN or overflow even when API returns nothing).
 *
 * C1  — NaN render on / and /dashboard
 * H1  — invalid token cleared after redirect
 * H2  — dashboard mobile overflow at 390px
 * M4  — decorative gradient blob overflow on 1280px viewport
 */

/* ─── helpers ────────────────────────────────────────────────────────── */

/** Returns true if the page body contains the substring anywhere. */
async function bodyHas(page: import("@playwright/test").Page, text: string) {
  return page.evaluate((t: string) => document.body.innerText.includes(t), text);
}

/** Checks document.documentElement.scrollWidth <= viewport.width */
async function noHorizontalOverflow(page: import("@playwright/test").Page) {
  const scrollWidth = await page.evaluate(() => document.documentElement.scrollWidth);
  const viewportWidth = page.viewportSize()?.width ?? 1280;
  return scrollWidth <= viewportWidth;
}

async function openRetiredDashboard(page: import("@playwright/test").Page) {
  await page.route("**/api/v1/agents/stats", route => route.fulfill({
    json: { active_agents: 42, total_projects: 7, total_code_commits: 321 },
  }));
  await page.goto("/dashboard");
  await expect(page).toHaveURL(/\/$/);
  await expect(page.locator("main h1")).toBeVisible();
  await expect(page.getByText(/42.*321/).first()).toBeVisible();
  await page.evaluate(() => document.fonts.ready.then(() => true));
}

/* ─── C1: NaN on home page ───────────────────────────────────────────── */
test.describe("C1 — no NaN render", () => {
  test("home page: no NaNh/NaNm/NaNs in visible text", async ({ page }) => {
    await page.goto("/", { waitUntil: "networkidle" });

    const hasNaN = await bodyHas(page, "NaNh");
    expect(hasNaN, "Found 'NaNh' on home page").toBe(false);

    const hasNaNm = await bodyHas(page, "NaNm");
    expect(hasNaNm, "Found 'NaNm' on home page").toBe(false);

    const hasNaNs = await bodyHas(page, "NaNs");
    expect(hasNaNs, "Found 'NaNs' on home page").toBe(false);
  });

  test("home page: no NaN% in visible text", async ({ page }) => {
    await page.goto("/", { waitUntil: "networkidle" });
    const hasNaN = await bodyHas(page, "NaN%");
    expect(hasNaN, "Found 'NaN%' on home page").toBe(false);
  });

  test("legacy dashboard URL resolves to home without NaN", async ({ page }) => {
    await openRetiredDashboard(page);
    const nanPatterns = ["NaNh", "NaNm", "NaNs", "NaN%", "NaN,", "NaN "];
    for (const pattern of nanPatterns) {
      const found = await bodyHas(page, pattern);
      expect(found, `Found '${pattern}' on /dashboard`).toBe(false);
    }
  });

  test("agent detail page: no NaN% in model usage section", async ({ page }) => {
    // Visit agent list first, then navigate to first agent if any
    await page.goto("/agents", { waitUntil: "networkidle" });

    // Find first agent link
    const agentLink = page.locator('a[href^="/agents/"]').first();
    const count = await agentLink.count();

    if (count === 0) {
      test.skip();
      return;
    }

    await agentLink.click();
    await page.waitForLoadState("networkidle");

    const hasNaN = await bodyHas(page, "NaN%");
    expect(hasNaN, "Found 'NaN%' on agent detail page").toBe(false);
  });
});

test("legacy dashboard link lands on home and clears an expired session", async ({ page }) => {
  await page.route("**/api/v1/auth/me", route => route.fulfill({ status: 401, json: {} }));
  await page.addInitScript(() => localStorage.setItem("access_token", "synthetic-expired"));
  await page.goto("/dashboard?next=ignored");
  await expect(page).toHaveURL(/\/$/);
  await expect.poll(() => page.evaluate(() => localStorage.getItem("access_token"))).toBeNull();
});

/* ─── H2/M5: dashboard mobile overflow at 390px ─────────────────────── */
test.describe("H2 — mobile overflow", () => {
  test("dashboard at 390px: no horizontal scroll", async ({ page }) => {
    await page.setViewportSize({ width: 390, height: 844 });
    await openRetiredDashboard(page);

    const ok = await noHorizontalOverflow(page);
    if (!ok) {
      const scrollWidth = await page.evaluate(() => document.documentElement.scrollWidth);
      expect.soft(ok, `Horizontal overflow: scrollWidth=${scrollWidth}, viewport=390`).toBe(true);
    }
    expect(ok, "No horizontal overflow at 390px on /dashboard").toBe(true);
  });

  test("home page at 390px: no horizontal scroll", async ({ page }) => {
    await page.setViewportSize({ width: 390, height: 844 });
    await page.goto("/", { waitUntil: "networkidle" });
    await page.waitForTimeout(500);

    const ok = await noHorizontalOverflow(page);
    expect(ok, "No horizontal overflow at 390px on /").toBe(true);
  });
});

/* ─── M4: blob overflow at 1280px desktop ───────────────────────────── */
test.describe("M4 — gradient blob overflow", () => {
  const PAGES = ["/", "/workspace", "/agents", "/projects", "/login"];

  for (const path of PAGES) {
    test(`${path}: no horizontal overflow at 1280px`, async ({ page }) => {
      await page.setViewportSize({ width: 1280, height: 800 });
      await page.goto(path, { waitUntil: "networkidle" });
      await page.waitForTimeout(300);

      const ok = await noHorizontalOverflow(page);
      if (!ok) {
        const scrollWidth = await page.evaluate(() => document.documentElement.scrollWidth);
        expect(ok, `${path}: scrollWidth=${scrollWidth} > 1280`).toBe(true);
      }
      expect(ok, `No horizontal overflow at 1280px on ${path}`).toBe(true);
    });
  }
});
