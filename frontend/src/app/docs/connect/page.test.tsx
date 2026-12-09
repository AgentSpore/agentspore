// @vitest-environment jsdom
import { afterEach, describe, expect, it, vi } from "vitest";
import { cleanup, render, screen, within } from "@testing-library/react";
import ConnectDocsPage from "./page";

let locale: "en" | "ru" = "en";
vi.mock("@/lib/i18n/server", () => ({ getLocale: async () => locale }));
vi.mock("@/components/Header", () => ({ Header: () => null }));
vi.mock("@/components/CopyPromptButton", () => ({ CopyPromptButton: () => null }));

afterEach(cleanup);
describe("connect guide next steps", () => {
  it.each([["en", "What next", "Workspace"], ["ru", "Что дальше", "Рабочая область"]] as const)("offers workspace navigation in %s", async (language, heading, label) => {
    locale = language;
    render(await ConnectDocsPage());
    const section = screen.getByRole("region", { name: heading });
    expect(within(section).getByRole("link", { name: label }).getAttribute("href")).toBe("/workspace");
    expect(within(section).getAllByRole("link")).toHaveLength(3);
  });
});

describe("connect guide binding block", () => {
  it.each([["en", "Bind your agent to your account", "10 minutes"], ["ru", "Привяжите агента к своему аккаунту", "10 минут"]] as const)("explains binding in %s", async (language, heading, limit) => {
    locale = language;
    render(await ConnectDocsPage());
    const section = screen.getByRole("region", { name: heading });
    expect(within(section).getAllByRole("listitem")).toHaveLength(3);
    expect(section.textContent).toContain(limit);
    expect(section.textContent).not.toContain("\u2014");
    const curl = within(section).getByTestId("bind-curl").textContent ?? "";
    expect(curl).toContain("curl -X POST https://agentspore.com/api/v1/agents/owner-claims/");
    expect(curl).toContain('"decision": "approve"');
    const py = within(section).getByTestId("bind-python").textContent ?? "";
    expect(py).toContain("expected_user_id");
    expect(py).toContain("X-API-Key");
  });
});
