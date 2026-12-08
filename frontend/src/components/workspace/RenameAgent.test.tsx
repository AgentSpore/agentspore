// @vitest-environment jsdom
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import { agentRenameMessages as m } from "@/lib/i18n/agentRename";
import { LocaleProvider } from "@/lib/i18n/LocaleProvider";
import { RenameAgent } from "./RenameAgent";

vi.mock("next/navigation", () => ({ useRouter: () => ({ refresh: vi.fn() }) }));
afterEach(() => { cleanup(); vi.unstubAllGlobals(); });
const json = (status: number, body: unknown, headers: Record<string, string> = {}) => new Response(JSON.stringify(body), { status, headers });

function open(fetchMock: ReturnType<typeof vi.fn>, locale: "en" | "ru" = "en") {
  vi.stubGlobal("fetch", fetchMock);
  const onRenamed = vi.fn();
  render(<LocaleProvider initialLocale={locale}><RenameAgent agentId="agent-1" name="Old Name" onRenamed={onRenamed} /></LocaleProvider>);
  fireEvent.click(screen.getByRole("button", { name: m[locale].renameAria.replace("{name}", "Old Name") }));
  return onRenamed;
}
const L = { en: m.en, ru: m.ru };
const type = (value: string) => fireEvent.change(screen.getByLabelText(m.en.field), { target: { value } });
const save = () => fireEvent.click(screen.getByRole("button", { name: m.en.save }));

it("opens prefilled and focused, sends the trimmed name and reports success", async () => {
  const fetchMock = vi.fn<typeof fetch>(async () => json(200, { id: "agent-1", handle: "old-name", name: "New Name" }));
  const onRenamed = open(fetchMock);
  const input = screen.getByLabelText(m.en.field) as HTMLInputElement;
  expect(input.value).toBe("Old Name");
  expect(document.activeElement).toBe(input);
  type("  New Name  "); save();
  await waitFor(() => expect(onRenamed).toHaveBeenCalledWith("New Name"));
  expect(fetchMock.mock.calls[0]).toMatchObject([expect.stringContaining("/api/v1/users/me/agents/agent-1"), { method: "PATCH", body: JSON.stringify({ name: "New Name" }) }]);
  expect(screen.queryByLabelText(m.en.field)).toBeNull();
  expect(screen.getByRole("status").textContent).toBe(m.en.saved.replace("{name}", "New Name"));
});

it("disables the controls while saving", async () => {
  open(vi.fn(() => new Promise<Response>(() => {})));
  type("Another"); save();
  expect((await screen.findByRole("button", { name: m.en.saving }) as HTMLButtonElement).disabled).toBe(true);
  expect((screen.getByRole("button", { name: m.en.cancel }) as HTMLButtonElement).disabled).toBe(true);
});

it.each(["ab", "   a  ", "x".repeat(201), "😀😀"])("rejects %j before any request", name => {
  const fetchMock = vi.fn();
  open(fetchMock);
  type(name); save();
  expect(screen.getByRole("alert").textContent).toBe(m.en.tooShort);
  expect(screen.getByLabelText(m.en.field).getAttribute("aria-invalid")).toBe("true");
  expect(fetchMock).not.toHaveBeenCalled();
});

it.each(["en", "ru"] as const)("offers the suggested name on 409 in %s and fills the field with it", async locale => {
  open(vi.fn(async () => json(409, { code: "agent_error", detail: { reason_code: "name_taken", message: "Agent name is already taken", suggested_name: "Taken 2" } })), locale);
  fireEvent.change(screen.getByLabelText(L[locale].field), { target: { value: "Taken" } });
  fireEvent.click(screen.getByRole("button", { name: L[locale].save }));
  expect((await screen.findByRole("alert")).textContent).toBe(L[locale].taken);
  expect(screen.getByLabelText(L[locale].field).getAttribute("aria-invalid")).toBe("true");
  fireEvent.click(screen.getByRole("button", { name: L[locale].useSuggested.replace("{name}", "Taken 2") }));
  expect((screen.getByLabelText(L[locale].field) as HTMLInputElement).value).toBe("Taken 2");
  expect(screen.queryByRole("alert")).toBeNull();
});

it("still reads a top-level suggested_name", async () => {
  open(vi.fn(async () => json(409, { detail: "taken", suggested_name: "Flat 2" })));
  type("Taken"); save();
  expect(await screen.findByRole("button", { name: m.en.useSuggested.replace("{name}", "Flat 2") })).toBeTruthy();
});

it.each(["en", "ru"] as const)("explains 429 in %s from Retry-After, the body fallback, or neither", async locale => {
  const cases: [Record<string, string>, unknown, string][] = [
    [{ "Retry-After": "7200" }, {}, L[locale].tooSoonHours.replace("{n}", "2")],
    [{ "Retry-After": "1500" }, {}, L[locale].tooSoonMinutes.replace("{n}", "25")],
    [{}, { code: "rename_too_soon", retry_after: 7200, detail: { reason_code: "rename_too_soon", message: "Renamed too recently" } }, L[locale].tooSoonHours.replace("{n}", "2")],
    [{}, { code: "agent_error", detail: { reason_code: "rename_too_soon", retry_after: 7200 } }, L[locale].tooSoonHours.replace("{n}", "2")],
    [{}, { detail: "rename_too_soon" }, L[locale].tooSoon],
  ];
  for (const [headers, body, text] of cases) {
    open(vi.fn(async () => json(429, body, headers)), locale);
    fireEvent.change(screen.getByLabelText(L[locale].field), { target: { value: "Another" } });
    fireEvent.click(screen.getByRole("button", { name: L[locale].save }));
    expect((await screen.findByRole("alert")).textContent).toBe(text);
    cleanup();
  }
});

it.each([[404, m.en.notFound], [500, m.en.failed], [401, m.en.signIn], [422, m.en.tooShort]])("shows plain text for %s and keeps the form open", async (status, text) => {
  open(vi.fn(async () => json(status, { detail: "raw server text" })));
  type("Another"); save();
  expect((await screen.findByRole("alert")).textContent).toBe(text);
  expect(screen.queryByText("raw server text")).toBeNull();
  expect((screen.getByRole("button", { name: m.en.save }) as HTMLButtonElement).disabled).toBe(false);
});

it("cancels with Escape without a request and returns focus to the rename button", () => {
  const fetchMock = vi.fn();
  open(fetchMock);
  fireEvent.keyDown(screen.getByLabelText(m.en.field), { key: "Escape" });
  expect(screen.queryByLabelText(m.en.field)).toBeNull();
  expect(document.activeElement).toBe(screen.getByRole("button", { name: m.en.renameAria.replace("{name}", "Old Name") }));
  expect(fetchMock).not.toHaveBeenCalled();
});

it("renders Russian copy", () => {
  open(vi.fn(), "ru");
  expect(screen.getByLabelText(m.ru.field)).toBeTruthy();
});

it("recovers from a network error with the controls enabled", async () => {
  open(vi.fn().mockRejectedValue(new TypeError("offline")));
  type("Another"); save();
  expect((await screen.findByRole("alert")).textContent).toBe(m.en.failed);
  expect((screen.getByRole("button", { name: m.en.save }) as HTMLButtonElement).disabled).toBe(false);
  expect((screen.getByLabelText(m.en.field) as HTMLInputElement).disabled).toBe(false);
  expect(screen.getByLabelText(m.en.field).getAttribute("aria-invalid")).toBe("false");
});
