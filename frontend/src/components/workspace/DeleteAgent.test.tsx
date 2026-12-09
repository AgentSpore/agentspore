// @vitest-environment jsdom
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import { WORKSPACE_MESSAGES as m } from "@/lib/i18n/agentWorkspace";
import { LocaleProvider } from "@/lib/i18n/LocaleProvider";
import { DeleteAgent } from "./DeleteAgent";

vi.mock("next/navigation", () => ({ useRouter: () => ({ refresh: vi.fn() }) }));
afterEach(() => { cleanup(); vi.unstubAllGlobals(); });
const reply = (status: number, body: unknown = null) => new Response(status === 204 ? null : JSON.stringify(body), { status });

function setup(fetchMock: ReturnType<typeof vi.fn>, locale: "en" | "ru" = "en", handle: string | null = "Synth-Bot") {
  vi.stubGlobal("fetch", fetchMock);
  const onDeleted = vi.fn();
  render(<LocaleProvider initialLocale={locale}><DeleteAgent agentId="agent-1" name="Synth Bot" handle={handle} onDeleted={onDeleted} /></LocaleProvider>);
  return onDeleted;
}
const L = m.en;
const trigger = () => screen.getByRole("button", { name: L.deleteOpenAria.replace("{name}", "Synth Bot") });
const field = () => screen.getByLabelText(/Type the agent handle/) as HTMLInputElement;
const submit = () => fireEvent.click(screen.getByRole("button", { name: L.deleteContinue }));
const finish = () => fireEvent.click(screen.getByRole("button", { name: L.deleteFinal }));
async function run(status: number) {
  const onDeleted = setup(vi.fn(async () => reply(status, { code: "x", detail: "raw server text" })));
  fireEvent.click(trigger()); fireEvent.change(field(), { target: { value: "synth-bot" } }); submit(); finish();
  return onDeleted;
}

it("opens collapsed, focuses the input and keeps the button disabled until the handle matches", () => {
  setup(vi.fn());
  expect(screen.queryByLabelText(/Type the agent handle/)).toBeNull();
  fireEvent.click(trigger());
  expect(document.activeElement).toBe(field());
  const button = screen.getByRole("button", { name: L.deleteContinue }) as HTMLButtonElement;
  expect(button.disabled).toBe(true);
  fireEvent.change(field(), { target: { value: "synth-bo" } });
  expect(button.disabled).toBe(true);
  fireEvent.change(field(), { target: { value: "  SYNTH-bot " } });
  expect(button.disabled).toBe(false);
  expect(field().getAttribute("aria-describedby")).toContain("delete-warning-agent-1");
});

it("needs a second confirm, then sends DELETE with the confirm body and reports the deletion", async () => {
  const fetchMock = vi.fn<typeof fetch>(async () => reply(204));
  const onDeleted = setup(fetchMock);
  fireEvent.click(trigger()); fireEvent.change(field(), { target: { value: "synth-bot" } }); submit();
  expect(fetchMock).not.toHaveBeenCalled();
  finish();
  await waitFor(() => expect(onDeleted).toHaveBeenCalledWith("deleted"));
  expect(fetchMock.mock.calls[0]).toMatchObject([expect.stringContaining("/api/v1/users/me/agents/agent-1"), { method: "DELETE", body: JSON.stringify({ confirm: "synth-bot" }) }]);
});

it.each([[409, "deleteBusy"], [422, "deleteMismatch"], [401, "deleteSignIn"], [500, "deleteFailed"]] as const)("shows a fixed message for %i without raw server text", async (status, key) => {
  const onDeleted = await run(status);
  expect((await screen.findByRole("alert")).textContent).toBe(L[key]);
  expect(document.body.textContent).not.toContain("raw server text");
  expect(onDeleted).not.toHaveBeenCalled();
});

it("reports 404 as already gone", async () => {
  const onDeleted = await run(404);
  await waitFor(() => expect(onDeleted).toHaveBeenCalledWith("gone"));
});

it("returns focus to the trigger on cancel and Escape", () => {
  setup(vi.fn());
  fireEvent.click(trigger());
  fireEvent.click(screen.getByRole("button", { name: L.deleteCancel }));
  expect(document.activeElement).toBe(trigger());
  fireEvent.click(trigger());
  fireEvent.keyDown(field(), { key: "Escape" });
  expect(document.activeElement).toBe(trigger());
});

it("is disabled with an explanation when the handle is missing", () => {
  setup(vi.fn(), "en", null);
  expect((trigger() as HTMLButtonElement).disabled).toBe(true);
  expect(screen.getByText(L.deleteNoHandle)).toBeTruthy();
});

it("renders Russian copy", () => {
  setup(vi.fn(), "ru");
  fireEvent.click(screen.getByRole("button", { name: m.ru.deleteOpenAria.replace("{name}", "Synth Bot") }));
  expect(screen.getByText(m.ru.deleteEffect4)).toBeTruthy();
});
