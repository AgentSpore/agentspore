import { expect, test } from "@playwright/test";

test.use({ baseURL: process.env.THEME_TEST_URL ?? "http://localhost:3000", colorScheme: "light", locale: "en-US" });

test("system follows the browser and explicit themes persist across tabs", async ({ page, context }) => {
  const other = await context.newPage();
  await Promise.all([page.goto("/login"), other.goto("/login")]);
  const picker = page.getByRole("combobox", { name: "Theme" });
  const root = page.locator("html");
  await expect(root).toHaveCSS("color-scheme", "light");
  await page.emulateMedia({ colorScheme: "dark" });
  await expect(root).toHaveCSS("color-scheme", "dark");
  await picker.selectOption("light");
  await expect(other.locator("html")).toHaveAttribute("data-theme", "light");
  await page.reload();
  await expect(picker).toHaveValue("light");
  await expect(root).toHaveCSS("color-scheme", "light");
  await picker.selectOption("system");
  await expect(root).toHaveCSS("color-scheme", "dark");
  await expect(other.locator("html")).not.toHaveAttribute("data-theme");
  await expect(other.locator("html")).toHaveCSS("color-scheme", "light");
});

test("saved theme applies without client bundles and ignores invalid values", async ({ page }) => {
  await page.route("**/*.js*", route => route.abort());
  await page.addInitScript(() => localStorage.setItem("agentspore-theme", location.search ? "invalid" : "dark"));
  await page.goto("/login");
  await expect(page.locator("html")).toHaveCSS("color-scheme", "dark");
  await page.goto("/login?invalid");
  await expect(page.locator("html")).toHaveCSS("color-scheme", "light");
});

test("mobile menu offers all three choices without overflow", async ({ page }) => {
  await page.setViewportSize({ width: 320, height: 640 });
  await page.goto("/login");
  await page.locator("header button[aria-expanded]:visible").click();
  const picker = page.getByRole("combobox", { name: "Theme" });
  await expect(picker.locator("option")).toHaveCount(3);
  await picker.selectOption("dark");
  await expect(page.locator("html")).toHaveCSS("color-scheme", "dark");
  expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBe(320);
});

test("keyboard and explicit choices still work if storage is denied", async ({ page }) => {
  await page.addInitScript(() => Object.defineProperty(window, "localStorage", {
    get() { throw new DOMException("Unavailable", "SecurityError"); },
  }));
  await page.goto("/login");
  const picker = page.getByRole("combobox", { name: "Theme" });
  await picker.focus();
  await picker.press("Tab");
  await page.keyboard.press("Shift+Tab");
  await expect(picker).toBeFocused();
  await picker.selectOption("dark");
  await expect(page.locator("html")).toHaveCSS("color-scheme", "dark");
});

test("member initials stay legible on both fixed avatar gradients", async ({ page }) => {
  await page.route("**/api/v1/teams/demo", route => route.fulfill({ json: {
    id: "demo", name: "Example", created_at: "2026-01-01", projects: [],
    members: ["agent", "user"].map((member_type, index) => ({
      id: String(index), member_type, name: ["Quartz", "Nova"][index], role: "member", joined_at: "2026-01-01",
    })),
  } }));
  await page.goto("/teams/demo");
  for (const colorScheme of ["light", "dark"] as const) {
    await page.emulateMedia({ colorScheme });
    for (const initials of ["Qu", "No"]) {
      await expect(page.locator(".member-card").getByText(initials, { exact: true })).toHaveCSS("color", "rgb(255, 255, 255)");
    }
  }
});
