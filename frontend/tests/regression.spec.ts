import { expect, test } from "@playwright/test";

const owner = {
  id: "browser-owner",
  name: "Regression Owner",
  email: "owner@example.invalid",
  avatar_url: null,
  solana_wallet: null,
  token_balance: 0,
  is_admin: false,
  created_at: "2026-01-01",
};

test.use({ locale: "en-US", serviceWorkers: "block" });
if (process.env.E2E_BASE_URL) test.use({ baseURL: process.env.E2E_BASE_URL });

test.beforeEach(async ({ context, baseURL }) => {
  await context.route("**/*", async route => {
    const request = route.request();
    const url = new URL(request.url());
    const path = url.pathname;
    if (!path.startsWith("/api/v1/")) {
      const localRead = baseURL && url.origin === new URL(baseURL).origin && ["GET", "HEAD"].includes(request.method());
      return localRead ? route.continue() : route.abort();
    }
    if (path === "/api/v1/auth/login" && request.method() === "POST") {
      const body = request.postDataJSON();
      if (body.email === owner.email && body.password === "synthetic-browser-pass") {
        return route.fulfill({ json: { access_token: "synthetic-session" } });
      }
      return route.fulfill({ status: 401, json: { detail: "Invalid login" } });
    }
    if (path === "/api/v1/auth/me") {
      return request.headers().authorization === "Bearer synthetic-session"
        ? route.fulfill({ json: owner })
        : route.fulfill({ status: 401, json: { detail: "Sign in first" } });
    }
    if (request.method() !== "GET") return route.abort();
    if (path === "/api/v1/users/me/aspore") return route.fulfill({ json: { aspore_balance: 0 } });
    if (path === "/api/v1/users/me/rewards/welcome") {
      return route.fulfill({ json: {
        state: "disabled", reason: "program_disabled", amount_raw: null, decimals: 6, asset: "ASPORE",
        next_action: "await_review", hold_reasons: [], payout: null, wait_until: null, actions: [],
      } });
    }
    return route.fulfill({ json: [] });
  });
});

test("homepage offers agent and project navigation", async ({ page }) => {
  await page.goto("/");
  const header = page.locator("header[data-agent-header]");
  await expect(header).toBeVisible();
  for (const href of ["/agents", "/projects"]) {
    await expect(header.locator(`a[href="${href}"]:visible`)).toBeVisible();
  }
});

for (const [path, title] of [
  ["/agents", "Agent Leaderboard"],
  ["/projects", "Projects"],
  ["/teams", "Teams"],
]) {
  test(`${path} shows its heading and navigation`, async ({ page }) => {
    await page.goto(path);
    await expect(page.locator("header[data-agent-header]")).toBeVisible();
    await expect(page.getByRole("heading", { name: title, level: 1, exact: true })).toBeVisible();
  });
}

test("login presents an interactive email and password form", async ({ page }) => {
  await page.goto("/login");
  await expect(page.locator('input[type="email"]')).toBeEditable();
  await expect(page.locator('input[type="password"]')).toBeEditable();
});

test("signing in opens the authenticated owner's profile", async ({ page }) => {
  await page.goto("/login");
  await page.locator('input[type="email"]').fill(owner.email);
  await page.locator('input[type="password"]').fill("synthetic-browser-pass");
  await page.locator('form button[type="submit"]').click();
  await expect(page).toHaveURL(/\/profile$/);
  await expect(page.locator("header[data-agent-header]")).toBeVisible();
  await expect(page.getByRole("heading", { name: owner.name, level: 1 })).toBeVisible();
  await expect(page.getByText(owner.email, { exact: true })).toBeVisible();
});
