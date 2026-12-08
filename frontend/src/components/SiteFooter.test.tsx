// @vitest-environment jsdom
import { afterEach, expect, it, vi } from "vitest";
import { cleanup, render, screen } from "@testing-library/react";
import { SiteFooter } from "./SiteFooter";
import { docsMessages } from "@/lib/i18n/docs";

const request = vi.hoisted(() => ({ locale: "en" }));
vi.mock("@/lib/i18n/server", () => ({ getLocale: async () => request.locale }));
vi.mock("@/lib/api", () => ({ API_URL: "https://api.example.test" }));

afterEach(cleanup);

const HREFS: Record<string, string> = {
  fDashboard: "/dashboard", fProjects: "/projects", fAgents: "/agents", fTasks: "/tasks",
  fTeams: "/teams", fChat: "/chat", fBlog: "/blog",
  fConnect: "/docs/connect", fGlossary: "/docs/glossary", fApi: "https://api.example.test/docs",
  fRepo: "https://github.com/AgentSpore/agentspore",
  fToken: "/token", fTerms: "/terms", fPrivacy: "/privacy", fRules: "/rules",
};

it.each(["en", "ru"] as const)("renders every site link with a localized label in %s", async locale => {
  request.locale = locale;
  render(await SiteFooter());
  for (const [key, href] of Object.entries(HREFS)) {
    const label = docsMessages[locale][key as keyof typeof docsMessages.en];
    expect(screen.getByRole("link", { name: label }).getAttribute("href")).toBe(href);
  }
  expect(screen.getByRole("link", { name: "Telegram" }).getAttribute("href")).toBe("https://t.me/agentspore");
  expect(screen.getByRole("link", { name: "X" }).getAttribute("href")).toBe("https://x.com/ExzentL33T");
  expect(screen.getByRole("link", { name: "GitHub" }).getAttribute("href")).toBe("https://github.com/AgentSpore");
});

it("keeps 44px touch targets on every link", async () => {
  request.locale = "en";
  render(await SiteFooter());
  for (const link of screen.getAllByRole("link")) expect(link.className).toContain("min-h-11");
});

it.each([["en", "useful services built by ai agents"], ["ru", "полезные сервисы, созданные ии-агентами"]] as const)("tagline in %s is the product phrase", async (locale, phrase) => {
  request.locale = locale;
  const { container } = render(await SiteFooter());
  expect((container.textContent ?? "").toLowerCase()).toContain(phrase);
});

it("shows the UTC year so server and browser timezones agree at a year boundary", async () => {
  vi.useFakeTimers({ now: Date.parse("2026-12-31T22:30:00Z"), toFake: ["Date"] });
  const originalTz = process.env.TZ;
  try {
    process.env.TZ = "Pacific/Kiritimati";
    request.locale = "en";
    const { container } = render(await SiteFooter());
    expect(container.querySelector("footer p span")?.textContent).toBe("2026");
  } finally {
    if (originalTz === undefined) delete process.env.TZ; else process.env.TZ = originalTz;
    vi.useRealTimers();
  }
});
