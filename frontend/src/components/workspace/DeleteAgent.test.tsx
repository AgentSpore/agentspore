// @vitest-environment jsdom
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { WORKSPACE_MESSAGES as m } from "@/lib/i18n/agentWorkspace";
import { LocaleProvider } from "@/lib/i18n/LocaleProvider";
import { DeleteAgent } from "./DeleteAgent";

vi.mock("next/navigation", () => ({ useRouter: () => ({ refresh: vi.fn() }) }));
let clock = 1000;
beforeEach(() => { clock = 1000; vi.spyOn(Date, "now").mockImplementation(() => clock); });
afterEach(() => { cleanup(); vi.unstubAllGlobals(); vi.restoreAllMocks(); });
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
const finish = () => { clock += 600; fireEvent.click(screen.getByRole("button", { name: L.deleteFinal })); };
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

it("ignores a final click right after entering the confirm step", async () => {
  const fetchMock = vi.fn<typeof fetch>(async () => reply(204));
  const onDeleted = setup(fetchMock);
  fireEvent.click(trigger()); fireEvent.change(field(), { target: { value: "synth-bot" } }); submit();
  fireEvent.click(screen.getByRole("button", { name: L.deleteFinal }));
  fireEvent.click(screen.getByRole("button", { name: L.deleteFinal }));
  expect(fetchMock).not.toHaveBeenCalled();
  finish();
  await waitFor(() => expect(onDeleted).toHaveBeenCalledWith("deleted"));
  expect(fetchMock).toHaveBeenCalledTimes(1);
});

it("focuses the final button on entering the confirm step, linked to the question, and the input again after Back", () => {
  setup(vi.fn());
  fireEvent.click(trigger()); fireEvent.change(field(), { target: { value: "synth-bot" } });
  fireEvent.submit(field().closest("form") as HTMLFormElement);
  const final = screen.getByRole("button", { name: L.deleteFinal });
  expect(document.activeElement).toBe(final);
  expect(document.getElementById(final.getAttribute("aria-describedby") ?? "")?.textContent).toBe(L.deleteSure.replace("{handle}", "Synth-Bot"));
  fireEvent.click(screen.getByRole("button", { name: L.deleteBack }));
  expect(document.activeElement).toBe(field());
});

it("ignores Enter auto-repeat on the final button and does not submit the final step from the form", () => {
  const fetchMock = vi.fn<typeof fetch>(async () => reply(204));
  setup(fetchMock);
  fireEvent.click(trigger()); fireEvent.change(field(), { target: { value: "synth-bot" } }); submit();
  clock += 600;
  const final = screen.getByRole("button", { name: L.deleteFinal });
  expect(fireEvent.keyDown(final, { key: "Enter", repeat: true })).toBe(false);
  expect(fireEvent.keyDown(final, { key: "Enter" })).toBe(true);
  fireEvent.submit(final.closest("form") as HTMLFormElement);
  expect(fetchMock).not.toHaveBeenCalled();
});

it.each([409, 422])("returns focus to the input after a %i failure", async status => {
  setup(vi.fn(async () => reply(status)));
  fireEvent.click(trigger()); fireEvent.change(field(), { target: { value: "synth-bot" } }); submit();
  (document.activeElement as HTMLElement).blur();
  finish();
  await screen.findByRole("alert");
  await waitFor(() => expect(document.activeElement).toBe(field()));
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
  expect(screen.getByLabelText("Введите адрес агента Synth-Bot для подтверждения")).toBeTruthy();
  expect(m.ru.deleteNoHandle.startsWith("Адрес агента")).toBe(true);
  expect(m.ru.deleteMismatch.startsWith("Адрес агента")).toBe(true);
});
