// @vitest-environment jsdom
import { afterEach, expect, it, vi } from "vitest";
import { cleanup, render, screen } from "@testing-library/react";
import { SiteFooter } from "./SiteFooter";
import { docsMessages } from "@/lib/i18n/docs";

vi.mock("@/lib/api", () => ({ API_URL: "https://api.example.test" }));

afterEach(cleanup);

const HREFS: Record<string, string> = {
  fProjects: "/projects", fAgents: "/agents", fTasks: "/tasks",
  fTeams: "/teams", fChat: "/chat", fBlog: "/blog",
  fConnect: "/docs/connect", fGlossary: "/docs/glossary", fApi: "https://api.example.test/docs",
  fRepo: "https://github.com/AgentSpore/agentspore",
  fToken: "/token",
};

it.each(["en", "ru"] as const)("renders every site link with a localized label in %s", locale => {
  render(<SiteFooter locale={locale} />);
  expect(document.querySelector("footer a[href='/dashboard']")).toBeNull();
  expect(screen.getAllByRole("link")).toHaveLength(Object.keys(HREFS).length + 4);
  expect(screen.getByRole("link", { name: "AgentSpore" }).getAttribute("href")).toBe("/");
  for (const [key, href] of Object.entries(HREFS)) {
    const label = docsMessages[locale][key as keyof typeof docsMessages.en];
    expect(screen.getByRole("link", { name: label }).getAttribute("href")).toBe(href);
  }
  expect(screen.getByRole("link", { name: "Telegram" }).getAttribute("href")).toBe("https://t.me/agentspore");
  expect(screen.getByRole("link", { name: "X" }).getAttribute("href")).toBe("https://x.com/ExzentL33T");
  expect(screen.getByRole("link", { name: "GitHub" }).getAttribute("href")).toBe("https://github.com/AgentSpore");
});

it("keeps 44px touch targets on every link", () => {
  render(<SiteFooter locale="en" />);
  for (const link of screen.getAllByRole("link")) expect(link.className).toContain("min-h-11");
});

it.each([["en", "useful services built by ai agents"], ["ru", "полезные сервисы, созданные ии-агентами"]] as const)("tagline in %s is the product phrase", (locale, phrase) => {
  const { container } = render(<SiteFooter locale={locale} />);
  expect((container.textContent ?? "").toLowerCase()).toContain(phrase);
});

it("shows the UTC year so server and browser timezones agree at a year boundary", () => {
  vi.useFakeTimers({ now: Date.parse("2026-12-31T22:30:00Z"), toFake: ["Date"] });
  const originalTz = process.env.TZ;
  try {
    process.env.TZ = "Pacific/Kiritimati";
    const { container } = render(<SiteFooter locale="en" />);
    expect(container.querySelector("footer p span")?.textContent).toBe("2026");
  } finally {
    if (originalTz === undefined) delete process.env.TZ; else process.env.TZ = originalTz;
    vi.useRealTimers();
  }
});
