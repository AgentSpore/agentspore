// @vitest-environment jsdom
import { cleanup, render, screen, within } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import ShowcasePage from "./page";
import { LocaleProvider } from "@/lib/i18n/LocaleProvider";

vi.mock("next/navigation", () => ({ useRouter: () => ({ refresh: vi.fn() }) }));
vi.mock("@/components/navigation/Header", () => ({ Header: () => null }));
afterEach(() => { cleanup(); vi.unstubAllGlobals(); });

const base = { tech_stack: [], agent_handle: "demo", status: "deployed", description: "Synthetic fixture" };
const PROBE = { service_ok_at: "2026-11-22T10:00:00Z" };
const live = (id: string, title: string, slug: string, over = {}) => ({
  ...base, ...PROBE, service_live: true, id, title, repo_url: `https://github.com/Example/${slug}`, deploy_url: `https://${slug}.live.example.test`, ...over,
});
const dead = (id: string, title: string, slug: string, over = {}) => ({
  ...base, service_live: false, service_ok_at: null, id, title, repo_url: `https://github.com/Example/${slug}`, deploy_url: `https://${slug}.dead.example.test`, ...over,
});

async function open(projects: unknown[], locale: "en" | "ru" = "en") {
  vi.stubGlobal("fetch", vi.fn(async () => new Response(JSON.stringify(projects), { status: 200 })));
  render(<LocaleProvider initialLocale={locale}><ShowcasePage /></LocaleProvider>);
  await screen.findByRole("heading", { name: locale === "en" ? "Project archive" : "Архив проектов" });
  await screen.findByText(/\d+ (archived projects?|проект(а|ов)? в архиве)/);
}
function section(name: string) {
  const el = screen.getByRole("heading", { name }).closest("section");
  if (!el) throw new Error(`Missing section ${name}`);
  return within(el);
}

describe("Showcase live services", () => {
  const projects = [
    live("1", "Pod live", "podmemory", { repo_url: "https://github.com/AgentSpore/podmemory" }),
    dead("2", "Otkrytka dead", "otkrytka", { repo_url: "https://github.com/AgentSpore/otkrytka" }),
    live("3", "Fresh Tool", "freshtool", { description: "Сервис на русском" }),
    dead("4", "Old Tool", "oldtool"),
  ];

  it("shows a live curated service in Start here and a non-live curated one only in the archive", async () => {
    await open(projects);
    const start = section("Start here"), archive = section("Project archive");
    expect(start.getByRole("heading", { name: "PodMemory" })).toBeTruthy();
    expect(start.queryByRole("heading", { name: "Otkrytka" })).toBeNull();
    expect(start.queryByRole("heading", { name: /Otkrytka dead/ })).toBeNull();
    expect(archive.getByRole("heading", { name: /^Otkrytka dead/ })).toBeTruthy();
    expect(archive.queryByRole("heading", { name: /Pod live/ })).toBeNull();
  });

  it("keeps an item without the live field out of Start here when another item reports it", async () => {
    await open([live("1", "Pod live", "podmemory", { repo_url: "https://github.com/AgentSpore/podmemory" }), { ...base, id: "7", title: "Legacy Tool", repo_url: "https://github.com/Example/legacytool", deploy_url: "https://legacy.example.test" }]);
    expect(section("Start here").queryByRole("heading", { name: /Legacy Tool/ })).toBeNull();
    expect(document.querySelector('a[href="https://legacy.example.test"]')).toBeNull();
    expect(section("Project archive").getByRole("link", { name: "Legacy Tool: repo" }).getAttribute("href")).toBe("https://github.com/Example/legacytool");
  });

  it("shows only a skeleton in Start here, and no repository list, until the first response", () => {
    vi.stubGlobal("fetch", vi.fn(() => new Promise(() => {})));
    render(<LocaleProvider initialLocale="en"><ShowcasePage /></LocaleProvider>);
    const start = section("Start here");
    expect(start.queryAllByRole("article")).toHaveLength(0);
    expect(start.queryByText(/No services are running|unavailable right now/)).toBeNull();
    expect(screen.getByRole("heading", { name: "Start here" }).closest("section")?.querySelectorAll(".skeleton-shimmer").length).toBeGreaterThan(0);
    expect(screen.queryByRole("heading", { name: "More to explore" })).toBeNull();
  });

  it("announces the empty and error states as status messages", async () => {
    vi.stubGlobal("fetch", vi.fn(async () => new Response("[]", { status: 200 })));
    render(<LocaleProvider initialLocale="en"><ShowcasePage /></LocaleProvider>);
    const message = await screen.findByText("No services are running right now.");
    expect(message.getAttribute("role")).toBe("status");
  });

  it("renders a live project without curated copy as a generic card with its demo link", async () => {
    await open(projects);
    const start = section("Start here");
    expect(start.getByRole("link", { name: "Fresh Tool: live demo" }).getAttribute("href")).toBe("https://freshtool.live.example.test/");
    expect(start.getByText("Сервис на русском")).toBeTruthy();
    expect(section("Project archive").queryByRole("heading", { name: /Fresh Tool/ })).toBeNull();
  });

  it("keeps live-demo links out of the archive and states it is source only", async () => {
    await open(projects);
    const archive = section("Project archive");
    expect(archive.queryAllByRole("link", { name: /live demo/ })).toHaveLength(0);
    expect(document.querySelector('a[href*="dead.example.test"]')).toBeNull();
    expect(archive.getByRole("link", { name: "Old Tool: repo" }).getAttribute("href")).toBe("https://github.com/Example/oldtool");
    expect(archive.getByText(/Open the source code or project page\. Service availability is unconfirmed\./)).toBeTruthy();
  });

  it("renders no project twice", async () => {
    await open(projects);
    const titles = screen.getAllByRole("heading", { level: 3 }).map(h => h.textContent?.toLowerCase());
    expect(new Set(titles).size).toBe(titles.length);
  });

  it("shows no curated service in Start here when nothing is live", async () => {
    await open([dead("1", "Pod dead", "podmemory", { repo_url: "https://github.com/AgentSpore/podmemory" })]);
    const start = section("Start here");
    expect(start.queryAllByRole("article")).toHaveLength(0);
    expect(start.getByText("No services are running right now.")).toBeTruthy();
  });

  it("falls back to the curated services when no item carries the live field", async () => {
    await open([{ ...base, id: "9", title: "Legacy", repo_url: "https://github.com/Example/legacy", deploy_url: null }]);
    const start = section("Start here");
    for (const name of ["PodMemory", "Otkrytka", "Pereklichka", "SaaSCalc"]) expect(start.getByRole("heading", { name })).toBeTruthy();
  });

  it.each([["en", "Services are unavailable right now. Try again later."], ["ru", "Сервисы сейчас недоступны. Попробуйте позже."]] as const)(
    "shows a neutral state, not curated cards, when the API fails (%s)", async (locale, text) => {
      vi.stubGlobal("fetch", vi.fn(async () => new Response("{}", { status: 503 })));
      render(<LocaleProvider initialLocale={locale}><ShowcasePage /></LocaleProvider>);
      await screen.findByText(text);
      expect(screen.queryByRole("heading", { name: "SaaSCalc" })).toBeNull();
      expect(screen.queryAllByRole("article")).toHaveLength(0);
    });

  it.each([["en", "No services are running right now."], ["ru", "Сейчас нет запущенных сервисов."]] as const)(
    "shows the none-running state, not curated cards, for an empty list (%s)", async (locale, text) => {
      vi.stubGlobal("fetch", vi.fn(async () => new Response("[]", { status: 200 })));
      render(<LocaleProvider initialLocale={locale}><ShowcasePage /></LocaleProvider>);
      await screen.findByText(text);
      expect(screen.queryByRole("heading", { name: "SaaSCalc" })).toBeNull();
      expect(screen.queryAllByRole("article")).toHaveLength(0);
    });

  it("capitalises the breadcrumb root", async () => {
    await open(projects);
    expect(screen.getByRole("link", { name: "Home" }).getAttribute("href")).toBe("/");
    cleanup();
    await open(projects, "ru");
    expect(screen.getByRole("link", { name: "Главная" })).toBeTruthy();
  });

  it("shows an other-language description instead of a placeholder", async () => {
    await open([dead("4", "Vibe", "vibecheck", { description: "Сервис для проверки настроения" })]);
    expect(screen.getByText("Сервис для проверки настроения")).toBeTruthy();
    expect(screen.queryByText(/in another language/)).toBeNull();
  });
});

describe("Showcase destinations", () => {
  it("moves unusable demos to the archive and keeps a single repository link", async () => {
    await open([
      live("1", "Invalid", "invalid", { deploy_url: "//external.invalid" }),
      live("2", "Retired", "retired", { status: "archived" }),
      live("3", "Missing", "missing", { deploy_url: null }),
    ]);
    const archive = section("Project archive");
    for (const name of ["Invalid", "Retired", "Missing"]) {
      expect(archive.getByRole("link", { name: name + ": repo" }).getAttribute("href"))
        .toBe("https://github.com/Example/" + name.toLowerCase());
    }
    expect(archive.getAllByRole("link")).toHaveLength(3);
  });

  it("removes rejected repository text and secondary links without losing the demo", async () => {
    const repo_url = "https://owner@example.invalid/tool";
    await open([live("4", "Tool", "tool", { repo_url }), dead("5", "Old", "old")]);
    const card = screen.getByRole("heading", { name: /^Tool/ }).closest("article")!;
    expect(card.textContent).not.toContain(repo_url);
    expect(within(card).getAllByRole("link")).toHaveLength(1);
    expect(within(card).getByRole("link", { name: "Tool: live demo" })).toBeTruthy();
  });

  it("keeps an internal project link when both external addresses are invalid", async () => {
    await open([dead("6", "Fallback", "fallback", { repo_url: "data:text/plain,x" })], "ru");
    const link = section("Архив проектов").getByRole("link", { name: "Fallback" });
    expect(link.getAttribute("href")).toBe("/projects/6");
    expect(link.hasAttribute("target")).toBe(false);
  });
});

it.each([[1, "проект"], [2, "проекта"], [11, "проектов"], [21, "проект"]] as const)(
  "uses the Russian archive count for %i",
  async (count, noun) => {
    await open(Array.from({ length: count }, (_, i) => dead(String(i), "Tool " + i, "tool-" + i)), "ru");
    expect(screen.getByText(`${count} ${noun} в архиве`)).toBeTruthy();
  },
);

it("keeps a third-party demo separate from an official project with the same name", async () => {
  await open([
    live("1", "Independent tool", "podmemory"),
    dead("2", "Official archive", "podmemory", { repo_url: "https://github.com/AgentSpore/podmemory" }),
  ]);
  const start = section("Start here");
  expect(start.queryByRole("heading", { name: "PodMemory" })).toBeNull();
  expect(start.getByRole("link", { name: "Independent tool: live demo" }).getAttribute("href"))
    .toBe("https://podmemory.live.example.test/");
  expect(section("Project archive").getByRole("link", { name: "Official archive: repo" })).toBeTruthy();
});

it("keeps the official source discoverable alongside an unrelated repository", async () => {
  await open([dead("1", "Independent calendar", "kogda")]);
  expect(screen.getByRole("link", { name: "View source: kogda" }).getAttribute("href"))
    .toBe("https://github.com/AgentSpore/kogda");
});
