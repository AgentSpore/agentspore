// @vitest-environment jsdom
import { afterEach, expect, it, vi } from "vitest";
import { cleanup, render, screen } from "@testing-library/react";
import TermsPage from "@/app/terms/page";
import RulesPage from "@/app/rules/page";
import ConsentProcessingPage from "@/app/consent/processing/page";
import ConsentPublicationPage from "@/app/consent/publication/page";
import { docsMessages } from "@/lib/i18n/docs";

vi.mock("@/lib/i18n/server", () => ({ getLocale: async () => "ru" }));
vi.mock("@/components/navigation/Header", () => ({ Header: () => null }));

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

const PAGES = [
  ["terms", TermsPage],
  ["content-rules", RulesPage],
  ["consent-processing", ConsentProcessingPage],
  ["consent-publication", ConsentPublicationPage],
] as const;

it.each(PAGES)("%s page renders the fetched text for the request locale", async (doc, Page) => {
  const fetchMock = vi.fn(async () => new Response(JSON.stringify({ doc, lang: "ru", version: "1.0", sha256: "x", markdown: `# Title ${doc}\n\nSee <script>x</script><img src=x onerror=boom> [mail](mailto:a@b.test)` })));
  vi.stubGlobal("fetch", fetchMock);
  const { container } = render(await Page());
  expect(fetchMock.mock.calls[0]).toEqual([expect.stringContaining(`/api/v1/legal/${doc}?lang=ru`), { cache: "no-store", signal: expect.any(AbortSignal) }]);
  expect(screen.getByRole("heading", { level: 1 }).textContent).toBe(`Title ${doc}`);
  expect(screen.getByText(`${docsMessages.ru.legalVersion} 1.0`)).toBeTruthy();
  expect(container.querySelector("script")).toBeNull();
  expect(container.textContent).not.toContain("onerror");
  expect(screen.getByRole("link", { name: "mail" }).getAttribute("href")).toBe("mailto:a@b.test");
});

it.each(PAGES)("%s page shows the error state when the API fails", async (_doc, Page) => {
  vi.stubGlobal("fetch", vi.fn(async () => new Response("down", { status: 502 })));
  render(await Page());
  expect(screen.getByRole("alert").textContent).toContain(docsMessages.ru.legalErrorTitle);
});

it("aborts the request after the 5 second timeout and shows the error state", async () => {
  const controller = new AbortController();
  const timeout = vi.spyOn(AbortSignal, "timeout").mockReturnValue(controller.signal);
  vi.stubGlobal("fetch", vi.fn((_url: string, init: RequestInit) => new Promise((_resolve, reject) => {
    if (init.signal?.aborted) reject(init.signal.reason);
    else init.signal?.addEventListener("abort", () => reject(init.signal?.reason));
  })));
  const pending = TermsPage();
  controller.abort(new DOMException("timed out", "TimeoutError"));
  render(await pending);
  expect(timeout).toHaveBeenCalledWith(5000);
  expect(screen.getByRole("alert").textContent).toContain(docsMessages.ru.legalErrorTitle);
  timeout.mockRestore();
});

it("shows the edition once when the document already includes it", async () => {
  const markdown = "# Agreement\n\nВерсия 2.0. Вступает в силу 2027-02-01.";
  vi.stubGlobal("fetch", vi.fn(async () => new Response(JSON.stringify({ version: "2.0", markdown }))));
  const { container } = render(await TermsPage());
  expect(container.textContent?.match(/Версия 2\.0/g)).toHaveLength(1);
  expect(container.textContent).toContain("2027-02-01");
});
