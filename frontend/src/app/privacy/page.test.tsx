// @vitest-environment jsdom
import { afterEach, expect, it, vi } from "vitest";
import { cleanup, render, screen } from "@testing-library/react";
import PrivacyPage from "./page";
import { docsMessages } from "@/lib/i18n/docs";

let locale: "en" | "ru" = "en";
vi.mock("@/lib/i18n/server", () => ({ getLocale: async () => locale }));
vi.mock("@/components/Header", () => ({ Header: () => null }));
vi.mock("@/components/SiteFooter", () => ({ SiteFooter: () => null }));

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

function stubFetch(response: Response | Error) {
  const fetchMock = vi.fn(async () => {
    if (response instanceof Error) throw response;
    return response;
  });
  vi.stubGlobal("fetch", fetchMock);
  return fetchMock;
}

it.each(["en", "ru"] as const)("renders the fetched privacy policy with its version in %s", async (language) => {
  locale = language;
  const fetchMock = stubFetch(new Response(JSON.stringify({ doc: "privacy", lang: language, version: "1.0", sha256: "x", markdown: "# Policy\n\n| A | B |\n|---|---|\n| one | two |" })));
  render(await PrivacyPage());
  expect(fetchMock.mock.calls[0]).toEqual([expect.stringContaining(`/api/v1/legal/privacy?lang=${language}`), { cache: "no-store", signal: expect.any(AbortSignal) }]);
  expect(screen.getByRole("heading", { level: 1, name: "Policy" })).toBeTruthy();
  expect(screen.getByRole("cell", { name: "one" })).toBeTruthy();
  expect(screen.getByText(`${docsMessages[language].legalVersion} 1.0`)).toBeTruthy();
});

it.each([new Response("nope", { status: 404 }), new Error("network down"), new DOMException("timed out", "TimeoutError")])("shows the error state when the API fails", async (failure) => {
  locale = "en";
  stubFetch(failure);
  render(await PrivacyPage());
  expect(screen.getByRole("alert").textContent).toContain(docsMessages.en.legalErrorTitle);
  expect(screen.queryByText(/Version/)).toBeNull();
});
