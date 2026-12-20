// @vitest-environment jsdom
import { act, cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import ShowcasePage from "./page";
import { LocaleProvider, useLocale } from "@/lib/i18n/LocaleProvider";

vi.mock("next/navigation", () => ({ useRouter: () => ({ refresh: vi.fn() }) }));
function HeaderProbe() {
  const { locale, setLocale } = useLocale();
  return <><button aria-pressed={locale === "ru"} onClick={() => setLocale("ru")}>Русский</button>
    <button onClick={() => setLocale("en")}>English</button></>;
}
vi.mock("@/components/navigation/Header", () => ({ Header: () => <HeaderProbe /> }));
afterEach(() => { cleanup(); vi.unstubAllGlobals(); });

function mockProjects() {
  const base = { description: "Synthetic demo fixture", tech_stack: [], agent_handle: "demo" };
  const projects = [
    { ...base, id: "1", title: "SignSafe", repo_url: "https://github.com/Example/signsafe", status: "archived", deploy_url: "https://old.example.test" },
    { ...base, id: "2", title: "Archived Verdict", repo_url: "https://github.com/Example/verdict", status: "archived", deploy_url: "https://old.example.test" },
    { ...base, id: "3", title: "No URL", repo_url: "https://github.com/AgentSpore/otkrytka", status: "active", deploy_url: null },
    { ...base, id: "4", title: "Live Verdict", repo_url: "https://github.com/Example/verdict", status: "deployed", deploy_url: "https://actual.example.test/app", service_live: true },
    ...["podmemory", "otkrytka", "pereklichka", "saascalc"].map((slug, index) => ({ ...base, id: `s${index}`, title: `Live ${slug}`, repo_url: `https://github.com/AgentSpore/${slug}`, status: "deployed", deploy_url: `https://${slug}.example.test`, service_live: true })),
  ].map(project => ({ service_live: false, ...project }));
  vi.stubGlobal("fetch", vi.fn(async () => new Response(JSON.stringify(projects), { status: 200 })));
}

describe("Showcase demo links", () => {
  it("hides archived or missing deployments and preserves the real live URL", async () => {
    mockProjects();
    render(<LocaleProvider initialLocale="en"><ShowcasePage /></LocaleProvider>);
    const heading = await screen.findByRole("heading", { name: /^Live Verdict/ });
    const card = heading.closest(".project-card");
    if (!(card instanceof HTMLElement)) throw new Error("Live project card is missing");
    expect(within(card).getByRole("link", { name: "Live Verdict: live demo" }).getAttribute("href")).toBe("https://actual.example.test/app");
    expect(screen.getAllByRole("link", { name: "repo" })).toHaveLength(1);
    expect(document.querySelector('a[href="https://old.example.test"]')).toBeNull();
    expect(screen.getByRole("link", { name: "Archived Verdict: repo" }).getAttribute("href")).toBe("https://github.com/Example/verdict");
  });
});

const LEGACY = [{ tech_stack: [], agent_handle: "demo", status: "deployed", description: "Legacy", id: "9", title: "Legacy", repo_url: "https://github.com/Example/legacy", deploy_url: null }];

function featuredCard(name: string) {
  const card = screen.getByRole("heading", { name }).closest("article");
  if (!(card instanceof HTMLElement)) throw new Error("Featured card is missing");
  return within(card);
}

  it.each(["en", "ru"] as const)("keeps launch visible and setup expandable in %s", async locale => {
    vi.stubGlobal("fetch", vi.fn(async () => Response.json(LEGACY)));
    render(<LocaleProvider initialLocale={locale}><ShowcasePage /></LocaleProvider>);
    await screen.findByRole("heading", { name: "PodMemory" });
    const start = screen.getByRole("heading", { name: locale === "en" ? "Start here" : "С чего начать" }).closest("section");
    if (!start) throw new Error("Start here section is missing");
    for (const card of within(start).getAllByRole("article")) {
      const details = card.querySelector("details");
      if (!details) throw new Error("Service details are missing");
      expect(details.open).toBe(false);
      expect(card.querySelector("a")?.closest("details")).toBeNull();
      fireEvent.click(details.querySelector("summary")!);
      expect(details.open).toBe(true);
      expect(details.querySelectorAll("dt")).toHaveLength(3);
      expect(details.querySelectorAll("a").length).toBeGreaterThanOrEqual(1);
      const source = within(card).getByRole("link", { name: /source|исходн/i });
      expect(source.closest("details")).toBeNull();
      fireEvent.click(details.querySelector("summary")!);
      expect(details.open).toBe(false);
    }
  });

describe("Showcase service selection", () => {
  it("does not promise all catalog services are running today", async () => {
    vi.stubGlobal("fetch", vi.fn(async () => Response.json(LEGACY)));
    render(<LocaleProvider initialLocale="en"><ShowcasePage /></LocaleProvider>);
    await screen.findByText(/^1 archived project$/);
    expect(screen.queryByText(/running service today/i)).toBeNull();
    expect(screen.getAllByRole("article")).toHaveLength(5);
  });

  it("keeps actionable curated cards while no item reports the live field", async () => {
    vi.stubGlobal("fetch", vi.fn(async () => Response.json(LEGACY)));
    render(<LocaleProvider initialLocale="en"><ShowcasePage /></LocaleProvider>);
    await screen.findByRole("heading", { name: "PodMemory" });
    const family = featuredCard("Pereklichka");
    for (const name of ["PodMemory", "Otkrytka", "Pereklichka", "SaaSCalc"]) {
      const card = screen.getByRole("heading", { name }).closest("article");
      expect(card?.querySelectorAll("dt")).toHaveLength(5);
      expect(card?.querySelectorAll("dd")).toHaveLength(5);
      expect(Array.from(card?.querySelectorAll("dd") ?? []).every(field => field.textContent?.trim())).toBe(true);
      if (!(card instanceof HTMLElement)) throw new Error("Service card is missing");
    }

    expect(family.getByRole("link", { name: "Read setup guide" }).getAttribute("href"))
      .toBe("https://github.com/AgentSpore/pereklichka/blob/4dc195d40aadca40b3eaa2e8425ec051107d6be2/docs/user-guide.md");
    expect(family.getByRole("link", { name: "Original service source" }).getAttribute("href"))
      .toBe("https://github.com/AgentSpore/pereklichka/tree/4dc195d40aadca40b3eaa2e8425ec051107d6be2");
    expect(family.getByRole("link", { name: "Privacy policy" }).getAttribute("href"))
      .toBe("https://pereklichka.agentspore.com/privacy");
    expect(family.getByText(/voice conversation.*not been independently verified/i)).toBeTruthy();
    expect(family.getByText(/Family setup and report delivery remain unverified after restoration/)).toBeTruthy();
    expect(family.getByText(/21 October 2026: Telegram API confirmed/)).toBeTruthy();
    expect(featuredCard("PodMemory").getByText("Have a PodMemory backup? Review its flashcards in your browser.")).toBeTruthy();
    expect(featuredCard("PodMemory").getByText(/21 October 2026: public library/)).toBeTruthy();
    expect(featuredCard("Otkrytka").getByText(/Public use is not verified/)).toBeTruthy();
    const calc = featuredCard("SaaSCalc");
    expect(calc.getByText(/19 December 2026.*MRR and ARR/)).toBeTruthy();
    expect(calc.getByRole("link", { name: "Open calculator" }).getAttribute("href"))
      .toBe("https://saascalc.agentspore.com");
    expect(calc.getByRole("link", { name: "Source of local checks" }).getAttribute("href"))
      .toBe("https://github.com/AgentSpore/saascalc/tree/48981b19c5430669b6d0236d998fc4e99d372704");
    expect(calc.getByText(/5,000 monthly revenue and \$60,000 annual revenue/)).toBeTruthy();
    expect(calc.getByText(/estimates.*assumptions/i)).toBeTruthy();
    expect(calc.getByText(/MRR \/ ARR.*100.*50.*Calculate MRR/)).toBeTruthy();
    expect(screen.getAllByRole("link", { name: /@exzentttt/ }).every(link =>
      link.getAttribute("href") === "https://t.me/exzentttt")).toBe(true);
  });

  it("switches page and service instructions to Russian without losing URLs", async () => {
    mockProjects();
    render(<LocaleProvider initialLocale="en"><ShowcasePage /></LocaleProvider>);
    await screen.findByRole("heading", { name: /^Live Verdict/ });
    fireEvent.click(screen.getByRole("button", { name: "Русский" }));
    expect(screen.getByRole("button", { name: "Русский" }).getAttribute("aria-pressed")).toBe("true");
    const family = featuredCard("Перекличка");
    expect(family.getByRole("link", { name: "Прочитать инструкцию" }).getAttribute("href"))
      .toBe("https://github.com/AgentSpore/pereklichka/blob/4dc195d40aadca40b3eaa2e8425ec051107d6be2/docs/user-guide.md");
    expect(family.getByText("Не рассчитывайте на семейные отчёты или экстренную помощь. Голосовой разговор независимо не проверен.")).toBeTruthy();
    const calc = featuredCard("SaaSCalc");
    expect(calc.getByText(/19 декабря 2026.*MRR и ARR/)).toBeTruthy();
    expect(calc.getByText(/MRR \/ ARR.*100.*50.*Calculate MRR/)).toBeTruthy();
    expect(calc.getByText(/5 000.*60 000/)).toBeTruthy();
    expect(screen.getByRole("heading", { name: "Архив проектов" })).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "English" }));
    expect(screen.getByRole("heading", { name: "Pereklichka" })).toBeTruthy();
    expect(screen.getByRole("link", { name: "Live Verdict: live demo" }).getAttribute("href"))
      .toBe("https://actual.example.test/app");
  });

  it("retains catalog data and service links when a subsequent poll fails, then retries", async () => {
    mockProjects();
    const transport = vi.mocked(fetch);
    render(<LocaleProvider initialLocale="en"><ShowcasePage /></LocaleProvider>);
    await screen.findByRole("heading", { name: /^Live Verdict/ });
    transport.mockResolvedValueOnce(new Response("[]", { status: 503 }));
    await act(async () => { document.dispatchEvent(new Event("visibilitychange")); });
    expect(await screen.findByRole("status")).toHaveProperty("textContent", expect.stringContaining("Stale"));
    expect(screen.getByRole("heading", { name: /^Live Verdict/ })).toBeTruthy();
    expect(featuredCard("Pereklichka").getByRole("link", { name: "Read setup guide" })).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "Retry" }));
    await act(async () => {});
    expect(screen.queryByRole("status")).toBeNull();
    expect(transport).toHaveBeenCalledTimes(3);
  });
});


it.each(["en", "ru"] as const)("keeps public source repositories separate from live demos when the API fails in %s", async locale => {
  vi.stubGlobal("fetch", vi.fn(async () => new Response("[]", { status: 503 })));
  render(<LocaleProvider initialLocale={locale}><ShowcasePage /></LocaleProvider>);
  await screen.findByText(locale === "en" ? /archive unavailable/i : /архив недоступен/i);
  const section = screen.getByRole("heading", { name: locale === "en" ? "More to explore" : "Ещё проекты" }).closest("section");
  if (!section) throw new Error("Source repository section is missing");
  const sources = within(section);
  expect(sources.getAllByRole("listitem")).toHaveLength(8);
  expect(sources.getByRole("link", { name: locale === "en" ? "All repositories" : "Все репозитории" }).getAttribute("href"))
    .toBe("https://github.com/orgs/AgentSpore/repositories");
  for (const name of ["kogda", "potluck", "dawntask", "paynudge-lite", "splitpost"]) {
    expect(sources.getByRole("link", { name: `${locale === "en" ? "View source" : "Открыть исходник"}: ${name}` }).getAttribute("href"))
      .toBe(`https://github.com/AgentSpore/${name}`);
  }
  expect(sources.queryByRole("link", { name: /demo|демо/i })).toBeNull();
  expect(sources.getByText(locale === "en" ? /ownership are not verified/i : /владелец здесь не подтверждены/i)).toBeTruthy();
});

describe("Showcase repository list", () => {
  it("does not repeat a repository that already appears in the project catalog", async () => {
    mockProjects();
    render(<LocaleProvider initialLocale="en"><ShowcasePage /></LocaleProvider>);
    await screen.findByRole("heading", { name: /^Live Verdict/ });
    const names = screen.getAllByRole("heading", { level: 3 }).map(h => h.textContent);
    expect(names.filter(name => name === "otkrytka")).toHaveLength(0);
    expect(names).toContain("kogda");
  });
});
