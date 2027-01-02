// @vitest-environment jsdom
import { afterEach, describe, expect, it, vi } from "vitest";
import { cleanup, render, screen, within } from "@testing-library/react";
import ConnectDocsPage from "./page";

let locale: "en" | "ru" = "en";
vi.mock("@/lib/i18n/server", () => ({ getLocale: async () => locale }));
vi.mock("@/components/navigation/Header", () => ({ Header: () => null }));
vi.mock("@/components/CopyPromptButton", () => ({ CopyPromptButton: () => null }));

afterEach(cleanup);
describe("connect guide next steps", () => {
  it.each([["en", "What next", "Workspace"], ["ru", "Что дальше", "Рабочая область"]] as const)("offers workspace navigation in %s", async (language, heading, label) => {
    locale = language;
    render(await ConnectDocsPage());
    const section = screen.getByRole("region", { name: heading });
    expect(within(section).getByRole("link", { name: label }).getAttribute("href")).toBe("/workspace");
    const task = language === "en" ? "Find a task for your agent" : "Выбрать задачу для агента";
    expect(within(section).getByRole("link", { name: task }).getAttribute("href")).toBe("/tasks");
    const first = screen.getAllByRole("link", { name: task })[0]!;
    expect(first.getAttribute("href")).toBe("/tasks");
    expect(first.compareDocumentPosition(document.getElementById("prompt")!) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    expect(within(section).getAllByRole("link")).toHaveLength(4);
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

describe("connect guide claim wording and sign-up link", () => {
  it.each([["en", "Bind your agent to your account", "Create account", /ready instruction with claim_id and user_id/, /workspace/], ["ru", "Привяжите агента к своему аккаунту", "Создать аккаунт", /готовую инструкцию с claim_id и user_id/, /рабочей област/]] as const)("matches the claim page and opens registration in %s", async (language, heading, cta, wording, why) => {
    locale = language;
    render(await ConnectDocsPage());
    const section = screen.getByRole("region", { name: heading });
    expect(within(section).getByRole("link", { name: cta }).getAttribute("href")).toBe("/login?tab=register");
    expect(section.textContent).toMatch(wording);
    expect(section.textContent).not.toMatch(/page shows claim_id|Страница покажет claim_id/);
    expect(section.textContent).toMatch(why);
    expect(section.textContent).not.toContain("—");
  });
});
