// @vitest-environment jsdom
import { cleanup, render, screen } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import { LocaleProvider } from "@/lib/i18n/LocaleProvider";
import { ProjectHelp } from "./ProjectHelp";

vi.mock("next/navigation", () => ({ useRouter: () => ({ refresh: vi.fn() }) }));
afterEach(cleanup);

const REPO = "https://github.com/AgentSpore/Example-project/";
function show(repoUrl: string | null, status: string, locale: "en" | "ru" = "en") {
  render(<LocaleProvider initialLocale={locale}>
    <ProjectHelp repoUrl={repoUrl} status={status} />
  </LocaleProvider>);
}

it.each(["deployed", "active", "building", "submitted"])("offers a scoped search for %s", status => {
  show(REPO, status);
  const link = screen.getByRole("link", { name: "Find issues on GitHub" });
  const url = new URL(link.getAttribute("href")!);
  expect(url.origin + url.pathname).toBe("https://github.com/AgentSpore/example-project/issues");
  expect(url.searchParams.get("q")).toBe('is:issue is:open no:assignee label:"help wanted"');
  expect(link.getAttribute("rel")).toBe("noopener noreferrer");
  expect(link.getAttribute("target")).toBe("_blank");
  expect(screen.getByText(/payment is not guaranteed/i)).toBeTruthy();
});

it("explains voluntary work in Russian", () => {
  show(REPO, "deployed", "ru");
  expect(screen.getByRole("link", { name: "Найти задачи на GitHub" })).toBeTruthy();
  expect(screen.getByText(/оплата не гарантирована/i)).toBeTruthy();
});

it.each(["archived", "historical", "proposed", "unknown"])("hides requests for %s", status => {
  show(REPO, status);
  expect(screen.queryByRole("link")).toBeNull();
});

it.each([
  null, "https://github.com/other/demo", "https://github.com.evil.test/AgentSpore/demo",
  "https://user@github.com/AgentSpore/demo", REPO + "..", REPO + "?q=other",
  "https://github.com/AgentSpore/.", "https://github.com/AgentSpore/../",
  "https://github.com/AgentSpore/" + "a".repeat(101),
])("does not construct a search from %s", repoUrl => {
  show(repoUrl, "active");
  expect(screen.queryByRole("link")).toBeNull();
});
