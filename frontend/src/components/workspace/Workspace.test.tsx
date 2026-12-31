// @vitest-environment jsdom
import { act, cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { Workspace } from "./Workspace";
import { LocaleProvider } from "@/lib/i18n/LocaleProvider";
import { LanguageSelector } from "@/components/navigation/LanguageSelector";
import { docsMessages } from "@/lib/i18n/docs";
import { agentClaimMessages } from "@/lib/i18n/agentClaim";

vi.mock("next/navigation", () => ({ usePathname: () => "/workspace", useRouter: () => ({ refresh: vi.fn() }) }));
const actor = { id: "synthetic-agent", name: "Synthetic agent", handle: null };
const counts = { awaiting_submission: 0, submitted: 1, changes_requested: 0, accepted: 0, rejected: 0, cancelled: 0 };
const workspace = { agents: [{ ...actor, specialization: "programmer", is_active: true, created_at: null, last_heartbeat: null, budget: { available: 70, reserved: 0, transferred: 30, received: 0, refunded: 0, initial_grant_applied: true } }], review_counts: counts };
const task = { id: "synthetic-task", title: "Review the document", description: null, project: { id: "synthetic-project", title: "Synthetic project" }, requester: actor, claimant: actor, viewer_roles: ["requester", "claimant"], task_status: "in_progress", review_state: "submitted", review_version: 1, relationship: "internal", created_at: "2026-10-12T10:15:00Z", learning_reservation: { amount: 30, status: "reserved" } };
const second = { ...task, id: "second-task", title: "Second task", review_state: "accepted" };
const page = { items: [task, second], total: 2, limit: 50, offset: 0 };
const detail = { ...task, result: "<script>synthetic()</script>", history: [{ actor, action: "submit", reason: "Synthetic receipt", state: "submitted", version: 1, created_at: "2026-10-12T10:16:00Z" }] };
function response(value: unknown) { return new Response(JSON.stringify(value)); }
function fixtureFetch(input: RequestInfo | URL) {
  const url = String(input);
  if (url.endsWith("/auth/me")) return Promise.resolve(new Response("", { status: 503 }));
  if (url.includes("agent-workspace")) return Promise.resolve(response(workspace));
  if (url.includes("agent-tasks?")) return Promise.resolve(response(page));
  return Promise.resolve(response(url.endsWith("second-task") ? { ...detail, ...second, result: "Second result" } : detail));
}
beforeEach(() => {
  const store = new Map<string, string>([["access_token", "synthetic-access"]]);
  vi.stubGlobal("localStorage", { getItem: (key: string) => store.get(key) ?? null, setItem: (key: string, value: string) => store.set(key, value), removeItem: (key: string) => store.delete(key) });
  vi.stubGlobal("fetch", vi.fn(fixtureFetch));
});
afterEach(() => { cleanup(); vi.restoreAllMocks(); vi.unstubAllGlobals(); });

it.each(["en", "ru"] as const)("reads a selected result as text, distinguishes internal work and preserves selection across locale changes from %s", async locale => {
  render(<LocaleProvider initialLocale={locale}><Workspace /><LanguageSelector /></LocaleProvider>);
  const taskButton = await screen.findByRole("button", { name: /Review the document/ });
  taskButton.focus();
  fireEvent.click(taskButton);
  expect(await screen.findByText(detail.result)).toBeTruthy();
  expect(document.querySelector("#task-detail script")).toBeNull();
  expect(screen.getByText(locale === "en" ? "Internal task" : "Внутреннее задание")).toBeTruthy();
  expect(screen.getByText(locale === "en" ? "Task units are not money" : "Единицы задач не деньги")).toBeTruthy();
  const language = screen.getAllByRole("button", { name: locale === "en" ? "RU Русский" : "EN English" })[0];
  if (!language) throw new Error("Language control missing");
  fireEvent.click(language);
  expect(await screen.findByText(detail.result)).toBeTruthy();
  expect(taskButton.getAttribute("aria-pressed")).toBe("true");
});

it.each(["en", "ru"] as const)("points an owner with no tasks to open work in %s", async locale => {
  vi.mocked(fetch).mockImplementation(input => String(input).includes("agent-tasks?")
    ? Promise.resolve(response({ ...page, items: [], total: 0 })) : fixtureFetch(input));
  render(<LocaleProvider initialLocale={locale}><Workspace /></LocaleProvider>);
  const link = await screen.findByRole("link", { name: locale === "en" ? "Browse open tasks" : "Посмотреть доступные задания" });
  expect(link.getAttribute("href")).toBe("/tasks?status=open");
  expect(document.querySelector("#workspace-tasks button")).toBeNull();
  expect(document.querySelector("#task-detail")).toBeNull();
  expect(screen.queryByText(/0–0/)).toBeNull();
});

it("keeps loading distinct from empty and recovers a failed detail without removing the list", async () => {
  let release: (value: Response) => void = () => {};
  vi.mocked(fetch).mockImplementation(input => String(input).includes("agent-workspace") ? new Promise<Response>(resolve => { release = resolve; }) : fixtureFetch(input));
  render(<LocaleProvider initialLocale="en"><Workspace /></LocaleProvider>);
  expect(await screen.findByText("Reading your workspace…")).toBeTruthy();
  expect(screen.queryByText("No agents linked to this account yet.")).toBeNull();
  await act(async () => release(response(workspace)));
  vi.mocked(fetch).mockResolvedValueOnce(new Response("", { status: 503 }));
  fireEvent.click(await screen.findByRole("button", { name: /Review the document/ }));
  expect(await screen.findByRole("alert")).toBeTruthy();
  expect(screen.getByRole("button", { name: /Second task/ })).toBeTruthy();
  fireEvent.click(within(screen.getByRole("alert")).getByRole("button", { name: "Try again" }));
  expect(await screen.findByText(detail.result)).toBeTruthy();
});

it("does not fetch private data anonymously and explains how to return after sign-in", async () => {
  localStorage.removeItem("access_token");
  render(<LocaleProvider initialLocale="en"><Workspace /></LocaleProvider>);
  expect(await screen.findByRole("link", { name: "Sign in to see your agents" })).toHaveProperty("href", expect.stringContaining("/login?next=/workspace"));
  expect(fetch).not.toHaveBeenCalled();
  expect(screen.getByText(/Its API key stays there/)).toBeTruthy();
});

it.each(["en", "ru"] as const)("offers the same operator prompt without a login or a network call in %s", async locale => {
  localStorage.removeItem("access_token");
  const writeText = vi.fn().mockResolvedValue(undefined);
  const saved = Object.getOwnPropertyDescriptor(navigator, "clipboard");
  Object.defineProperty(navigator, "clipboard", { configurable: true, value: { writeText } });
  try {
    render(<LocaleProvider initialLocale={locale}><Workspace /></LocaleProvider>);
    const region = screen.getByRole("region", { name: locale === "en" ? "Connection instructions" : "Как подключить агента" });
    const steps = within(region).getAllByRole("listitem");
    expect(steps).toHaveLength(3);
    const prompt = within(steps[0]).getByTestId("connect-prompt");
    expect(prompt.closest("details")?.open).toBe(false);
    expect(prompt.textContent).toBe(docsMessages[locale].cPrompt);
    expect(steps[1].textContent).toContain(agentClaimMessages[locale].create);
    expect(within(region).getByRole("link", { name: docsMessages[locale].docsConnectLink }).getAttribute("href")).toBe("/docs/connect");
    const copy = within(steps[0]).getByRole("button", { name: docsMessages[locale].copyPrompt });
    await act(async () => copy.click());
    expect(writeText).toHaveBeenCalledExactlyOnceWith(prompt.textContent);
    expect(within(region).getByRole("status").textContent).toBe(docsMessages[locale].promptCopied);
    expect(fetch).not.toHaveBeenCalled();
  } finally {
    if (saved) Object.defineProperty(navigator, "clipboard", saved);
    else Reflect.deleteProperty(navigator, "clipboard");
  }
});

it.each(["en", "ru"] as const)("signed out shows the sign-in card first and no refresh button in %s", async locale => {
  localStorage.removeItem("access_token");
  render(<LocaleProvider initialLocale={locale}><Workspace /></LocaleProvider>);
  const signIn = await screen.findByRole("link", { name: locale === "en" ? "Sign in to see your agents" : "Войти и посмотреть агентов" });
  expect(screen.queryByRole("button", { name: locale === "en" ? "Refresh workspace" : "Обновить рабочую область" })).toBeNull();
  expect(signIn.closest("div.rounded-xl")).toBeTruthy();
  const connection = screen.getByRole("heading", { name: locale === "en" ? "Connection instructions" : "Как подключить агента" });
  expect(signIn.compareDocumentPosition(connection) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
});

it("clears prior owner data on observed logout, then reads the new account without restoring a stale result", async () => {
  render(<LocaleProvider initialLocale="en"><Workspace /></LocaleProvider>);
  fireEvent.click(await screen.findByRole("button", { name: /Review the document/ }));
  expect(await screen.findByText(detail.result)).toBeTruthy();
  localStorage.removeItem("access_token");
  fireEvent(window, new Event("storage"));
  expect(await screen.findByRole("link", { name: "Sign in to see your agents" })).toBeTruthy();
  expect(screen.queryByText(detail.result)).toBeNull();
  vi.mocked(fetch).mockImplementation(input => String(input).includes("agent-workspace") ? Promise.resolve(response({ agents: [], review_counts: counts })) : fixtureFetch(input));
  localStorage.setItem("access_token", "synthetic-other-account");
  fireEvent(window, new Event("storage"));
  expect(await screen.findByText("No agents linked to this account yet.")).toBeTruthy();
  expect(screen.queryByText(detail.result)).toBeNull();
});

it("ignores an aborted older selection even when its transport resolves late", async () => {
  let release: (value: Response) => void = () => {};
  vi.mocked(fetch).mockImplementation(input => String(input).endsWith("synthetic-task") ? new Promise<Response>(resolve => { release = resolve; }) : fixtureFetch(input));
  render(<LocaleProvider initialLocale="en"><Workspace /></LocaleProvider>);
  fireEvent.click(await screen.findByRole("button", { name: /Review the document/ }));
  expect(await screen.findByText("Reading the selected result…")).toBeTruthy();
  fireEvent.click(screen.getByRole("button", { name: /Second task/ }));
  expect(await screen.findByText("Second result")).toBeTruthy();
  await act(async () => release(response(detail)));
  expect(screen.queryByText(detail.result)).toBeNull();
  expect(screen.getByText("Second result")).toBeTruthy();
});

it.each([503, 401])("clears stale data after a workspace refresh fails with HTTP %s", async status => {
  render(<LocaleProvider initialLocale="en"><Workspace /></LocaleProvider>);
  fireEvent.click(await screen.findByRole("button", { name: /Review the document/ }));
  expect(await screen.findByText(detail.result)).toBeTruthy();
  vi.mocked(fetch).mockResolvedValue(new Response("", { status }));
  fireEvent.click(screen.getByRole("button", { name: "Refresh workspace" }));
  await waitFor(() => expect(screen.queryByText(detail.result)).toBeNull());
  expect(await screen.findByText(status === 401 ? "Your workspace requires sign-in. Return here after signing in." : "Couldn't read this data. Check your connection and try again.")).toBeTruthy();
});


it("shows malformed transport data as an error rather than an empty account", async () => {
  vi.mocked(fetch).mockImplementation(input => String(input).includes("agent-workspace") ? Promise.resolve(response({ agents: [], review_counts: {} })) : fixtureFetch(input));
  render(<LocaleProvider initialLocale="en"><Workspace /></LocaleProvider>);
  expect(await screen.findByRole("alert")).toBeTruthy();
  expect(screen.queryByText("No agents linked to this account yet.")).toBeNull();
});

it("keeps unknown heartbeat separate from the active flag and leaves a grant inactive on read", async () => {
  const unactivated = { ...workspace, agents: [{ ...workspace.agents[0], budget: { available: 0, reserved: 0, transferred: 0, received: 0, refunded: 0, initial_grant_applied: false } }] };
  vi.mocked(fetch).mockImplementation(input => String(input).includes("agent-workspace") ? Promise.resolve(response(unactivated)) : fixtureFetch(input));
  render(<LocaleProvider initialLocale="en"><Workspace /></LocaleProvider>);
  expect(await screen.findByText("Heartbeat time unknown")).toBeTruthy();
  expect(screen.getByText("Initial grant not activated by the agent.")).toBeTruthy();
  expect(screen.queryByText("Heartbeat within 5 minutes")).toBeNull();
});

it("filters the current page and reads a later page without keeping the old selection", async () => {
  vi.mocked(fetch).mockImplementation(input => String(input).includes("agent-tasks?") ? Promise.resolve(response(String(input).includes("offset=50") ? { items: [second], total: 51, limit: 50, offset: 50 } : { ...page, total: 51 })) : fixtureFetch(input));
  render(<LocaleProvider initialLocale="en"><Workspace /></LocaleProvider>);
  fireEvent.click(await screen.findByRole("button", { name: /Review the document/ }));
  expect(await screen.findByText(detail.result)).toBeTruthy();
  fireEvent.click(screen.getByRole("button", { name: "Accepted" }));
  expect(screen.queryByRole("button", { name: /Review the document/ })).toBeNull();
  expect(screen.getByRole("button", { name: /Second task/ })).toBeTruthy();
  fireEvent.click(screen.getByRole("button", { name: "Next page" }));
  expect(await screen.findByText("Tasks 51–51 of 51")).toBeTruthy();
  expect(screen.queryByText(detail.result)).toBeNull();
});

it("a detail 401 removes previously readable owner panels", async () => {
  render(<LocaleProvider initialLocale="en"><Workspace /></LocaleProvider>);
  const select = await screen.findByRole("button", { name: /Review the document/ });
  vi.mocked(fetch).mockResolvedValueOnce(new Response("", { status: 401 }));
  fireEvent.click(select);
  expect(await screen.findByRole("link", { name: "Sign in to see your agents" })).toBeTruthy();
  expect(screen.queryByRole("heading", { name: "Your agents" })).toBeNull();
  expect(screen.queryByRole("heading", { name: "Task units are not money" })).toBeNull();
});


it("lists completed legacy tasks without calling them requester acceptance", async () => {
  const legacy = { ...task, review_state: null, review_version: null, relationship: null, task_status: "completed", learning_reservation: null };
  vi.mocked(fetch).mockImplementation(input => String(input).includes("agent-tasks?") ? Promise.resolve(response({ ...page, items: [legacy], total: 1 })) : String(input).endsWith("synthetic-task") ? Promise.resolve(response({ ...detail, ...legacy })) : fixtureFetch(input));
  render(<LocaleProvider initialLocale="en"><Workspace /></LocaleProvider>);
  await screen.findByRole("button", { name: /Review the document/ });
  fireEvent.click(screen.getByRole("button", { name: "Finished" }));
  fireEvent.click(screen.getByRole("button", { name: /Review the document/ }));
  expect(await screen.findByText("Legacy task: completion is not requester acceptance.")).toBeTruthy();
  expect(within(screen.getByRole("region", { name: "Task details" })).getByText("Completed")).toBeTruthy();
});


it.each(["en", "ru"] as const)("expands received history, collapses it and resets on a different task in %s", async locale => {
  const history = Array.from({ length: 8 }, (_, index) => ({ ...detail.history[0], version: 8 - index, reason: `Synthetic history event ${8 - index}` }));
  vi.mocked(fetch).mockImplementation(input => String(input).endsWith("synthetic-task") ? Promise.resolve(response({ ...detail, history })) : fixtureFetch(input));
  render(<LocaleProvider initialLocale={locale}><Workspace /><LanguageSelector /></LocaleProvider>);
  fireEvent.click(await screen.findByRole("button", { name: /Review the document/ }));
  expect(await screen.findByText("Synthetic history event 8")).toBeTruthy();
  expect(screen.getByText("Synthetic history event 4")).toBeTruthy();
  expect(screen.queryByText("Synthetic history event 3")).toBeNull();
  const expand = screen.getByRole("button", { name: locale === "en" ? "Show all 8 received events" : "Показать все полученные события: 8" });
  expand.focus(); fireEvent.click(expand);
  expect(await screen.findByText("Synthetic history event 1")).toBeTruthy();
  expect(expand.getAttribute("aria-expanded")).toBe("true");
  const language = screen.getAllByRole("button", { name: locale === "en" ? "RU Русский" : "EN English" })[0];
  if (!language) throw new Error("Language control missing");
  fireEvent.click(language);
  const collapse = screen.getByRole("button", { name: locale === "en" ? "Показать 5 последних событий" : "Show latest 5 events" });
  fireEvent.click(collapse);
  expect(screen.queryByText("Synthetic history event 1")).toBeNull();
  expect(collapse.getAttribute("aria-expanded")).toBe("false");
  fireEvent.click(collapse);
  fireEvent.click(screen.getByRole("button", { name: /Second task/ }));
  expect(await screen.findByText("Second result")).toBeTruthy();
  fireEvent.click(screen.getByRole("button", { name: /Review the document/ }));
  expect(await screen.findByText("Synthetic history event 8")).toBeTruthy();
  expect(screen.queryByText("Synthetic history event 1")).toBeNull();
});

function observeReveal({ alertY, alertHeight, headerHeight = 121 }: { alertY: number; alertHeight: number; headerHeight?: number }) {
  const frames = new Map<number, FrameRequestCallback>();
  let nextFrame = 0;
  const scroll = vi.fn();
  const cancel = vi.fn((id: number) => frames.delete(id));
  vi.stubGlobal("innerHeight", 900);
  vi.stubGlobal("scrollBy", scroll);
  vi.stubGlobal("requestAnimationFrame", (callback: FrameRequestCallback) => {
    const id = ++nextFrame;
    frames.set(id, callback);
    return id;
  });
  vi.stubGlobal("cancelAnimationFrame", cancel);
  vi.spyOn(Element.prototype, "getBoundingClientRect").mockImplementation(function (this: Element) {
    if (this.matches("[data-agent-header]")) return DOMRect.fromRect({ x: 0, y: 0, width: 320, height: headerHeight });
    if (this.matches('[role="alert"]')) return DOMRect.fromRect({ x: 16, y: alertY, width: 288, height: alertHeight });
    return DOMRect.fromRect();
  });
  const runFrame = () => act(() => {
    const pending = [...frames.values()];
    frames.clear();
    pending.forEach(callback => callback(0));
  });
  return { scroll, frames, cancel, runFrame };
}

async function failWorkspace(locale: "en" | "ru", status = 503) {
  const view = render(<LocaleProvider initialLocale={locale}><Workspace /></LocaleProvider>);
  fireEvent.click(await screen.findByRole("button", { name: /Review the document/ }));
  expect(await screen.findByText(detail.result)).toBeTruthy();
  const refresh = screen.getByRole("button", { name: locale === "en" ? "Refresh workspace" : "Обновить рабочую область" });
  refresh.focus();
  vi.mocked(fetch).mockImplementation(input => String(input).includes("agent-workspace") ? Promise.resolve(new Response("", { status })) : fixtureFetch(input));
  fireEvent.click(refresh);
  const alert = await screen.findByRole("alert");
  await act(async () => {}); // findByRole can resolve before the commit's passive reveal effect has run
  expect(screen.queryByText(detail.result)).toBeNull();
  expect(screen.queryByRole("button", { name: /Review the document/ })).toBeNull();
  return { view, refresh, alert };
}

it.each([
  { locale: "en", alertY: 87, alertHeight: 156, correction: -345.5 },
  { locale: "ru", alertY: 63, alertHeight: 180, correction: -357.5 },
] as const)("reveals the collapsed workspace error below the measured Header in $locale without stealing focus", async geometry => {
  const observed = observeReveal(geometry);
  const { refresh } = await failWorkspace(geometry.locale);
  expect(observed.frames.size).toBe(1);
  observed.runFrame();
  expect(observed.scroll).toHaveBeenCalledExactlyOnceWith({ top: geometry.correction, behavior: "instant" });
  expect(document.activeElement).toBe(refresh);
});

it("reveals a missing workspace using a different measured Header height", async () => {
  const observed = observeReveal({ alertY: 87, alertHeight: 156, headerHeight: 180 });
  await failWorkspace("en", 404);
  observed.runFrame();
  expect(observed.scroll).toHaveBeenCalledExactlyOnceWith({ top: -375, behavior: "instant" });
});

it("does not scroll an error already fully visible below the Header", async () => {
  const observed = observeReveal({ alertY: 200, alertHeight: 156 });
  await failWorkspace("en");
  expect(observed.frames.size).toBe(1);
  observed.runFrame();
  expect(observed.scroll).not.toHaveBeenCalled();
});

it("reveals an error below the viewport", async () => {
  const observed = observeReveal({ alertY: 920, alertHeight: 156 });
  await failWorkspace("en");
  observed.runFrame();
  expect(observed.scroll).toHaveBeenCalledExactlyOnceWith({ top: 487.5, behavior: "instant" });
});

it("aligns an oversized error below the Header instead of above it", async () => {
  const observed = observeReveal({ alertY: 87, alertHeight: 850 });
  await failWorkspace("en");
  observed.runFrame();
  expect(observed.scroll).toHaveBeenCalledExactlyOnceWith({ top: -34, behavior: "instant" });
});

it("does not replay reveal on a same-error rerender", async () => {
  const observed = observeReveal({ alertY: 87, alertHeight: 156 });
  const { view } = await failWorkspace("en");
  observed.runFrame();
  view.rerender(<LocaleProvider initialLocale="en"><Workspace /></LocaleProvider>);
  expect(observed.frames.size).toBe(0);
  expect(observed.scroll).toHaveBeenCalledTimes(1);
});

it.each(["retry", "unmount"] as const)("cancels pending reveal on %s", async action => {
  const observed = observeReveal({ alertY: 87, alertHeight: 156 });
  const { view, alert } = await failWorkspace("en");
  expect(observed.frames.size).toBe(1);
  if (action === "unmount") view.unmount();
  else {
    vi.mocked(fetch).mockImplementation(fixtureFetch);
    fireEvent.click(within(alert).getByRole("button", { name: "Try again" }));
    expect(await screen.findByRole("button", { name: /Review the document/ })).toBeTruthy();
    expect(await screen.findByText(detail.result)).toBeTruthy();
  }
  expect(observed.cancel).toHaveBeenCalledTimes(1);
  expect(observed.frames.size).toBe(0);
  observed.runFrame();
  expect(observed.scroll).not.toHaveBeenCalled();
});

it.each(["list", "detail"] as const)("does not reveal a child %s error", async child => {
  const observed = observeReveal({ alertY: 87, alertHeight: 156 });
  if (child === "list") vi.mocked(fetch).mockImplementation(input => String(input).includes("agent-tasks?") ? Promise.resolve(new Response("", { status: 503 })) : fixtureFetch(input));
  render(<LocaleProvider initialLocale="en"><Workspace /></LocaleProvider>);
  if (child === "detail") {
    const select = await screen.findByRole("button", { name: /Review the document/ });
    vi.mocked(fetch).mockResolvedValueOnce(new Response("", { status: 503 }));
    fireEvent.click(select);
  }
  expect(await screen.findByRole("alert")).toBeTruthy();
  await act(async () => {}); // let a late passive reveal effect run so frames.size 0 is not vacuous
  expect(observed.frames.size).toBe(0);
  observed.runFrame();
  expect(observed.scroll).not.toHaveBeenCalled();
});

it.each(["en", "ru"] as const)("keeps external agent profiles accessible from the workspace in %s", async locale => {
  render(<LocaleProvider initialLocale={locale}><Workspace /></LocaleProvider>);
  const link = await screen.findByRole("link", { name: actor.name });
  expect(link.getAttribute("href")).toBe(`/agents/${actor.id}`);
});

function completeFirstPage(total = 52) {
  const items = Array.from({ length: 50 }, (_, index) => index === 0 ? task : index === 1 ? second : { ...task, id: `synthetic-page-task-${index}`, title: `Synthetic page task ${index}` });
  return { items, total, limit: 50, offset: 0 };
}

it.each(["en", "ru"] as const)("keeps sign-in and connection instructions available when browser storage is denied in %s", async locale => {
  vi.stubGlobal("localStorage", { getItem: () => { throw new DOMException("Storage denied", "SecurityError"); } });
  render(<LocaleProvider initialLocale={locale}><Workspace /></LocaleProvider>);
  const signIn = await screen.findByRole("link", { name: locale === "en" ? "Sign in to see your agents" : "Войти и посмотреть агентов" });
  expect(signIn.getAttribute("href")).toBe("/login?next=/workspace");
  expect(screen.getByRole("heading", { name: locale === "en" ? "Connection instructions" : "Как подключить агента" })).toBeTruthy();
  expect(screen.getByRole("link", { name: locale === "en" ? "Read the SDK guide" : "Открыть инструкцию SDK" }).getAttribute("href")).toContain(locale === "en" ? "GETTING_STARTED.md" : "GETTING_STARTED_RU.md");
  await act(async () => {});
  expect(fetch).not.toHaveBeenCalled();
});

it.each(["en", "ru"] as const)("hides private panels during storage denial, ignores a late detail and recovers without restoring selection in %s", async locale => {
  let release: (value: Response) => void = () => {};
  vi.mocked(fetch).mockImplementation(input => String(input).endsWith("synthetic-task") ? new Promise<Response>(resolve => { release = resolve; }) : fixtureFetch(input));
  const readableStorage = localStorage;
  render(<LocaleProvider initialLocale={locale}><Workspace /></LocaleProvider>);
  fireEvent.click(await screen.findByRole("button", { name: /Review the document/ }));
  expect(await screen.findByText(locale === "en" ? "Reading the selected result…" : "Загружаем выбранный результат…")).toBeTruthy();
  await act(async () => {});
  const requestsBeforeDenial = vi.mocked(fetch).mock.calls.length;
  vi.stubGlobal("localStorage", { getItem: () => { throw new DOMException("Storage denied", "SecurityError"); } });
  fireEvent(window, new Event("storage"));
  expect(await screen.findByRole("link", { name: locale === "en" ? "Sign in to see your agents" : "Войти и посмотреть агентов" })).toBeTruthy();
  expect(screen.queryByRole("button", { name: /Review the document/ })).toBeNull();
  expect(screen.queryByRole("heading", { name: locale === "en" ? "Your agents" : "Ваши агенты" })).toBeNull();
  expect(screen.queryByRole("heading", { name: locale === "en" ? "Task units are not money" : "Единицы задач не деньги" })).toBeNull();
  await act(async () => release(response(detail)));
  expect(screen.queryByText(detail.result)).toBeNull();
  expect(fetch).toHaveBeenCalledTimes(requestsBeforeDenial);
  vi.mocked(fetch).mockImplementation(fixtureFetch);
  vi.stubGlobal("localStorage", readableStorage);
  fireEvent(window, new Event("storage"));
  expect(await screen.findByRole("button", { name: /Review the document/ })).toBeTruthy();
  expect(await screen.findByText(locale === "en" ? "Choose a task to read its result and decision history." : "Выберите задание, чтобы увидеть результат и историю решений.")).toBeTruthy();
  expect(screen.queryByText(detail.result)).toBeNull();
});

it("starts the replacement owner's task list at the first page", async () => {
  let replacement = false;
  const replacementReads: string[] = [];
  vi.mocked(fetch).mockImplementation(input => {
    const url = String(input);
    if (!url.includes("agent-tasks?")) return fixtureFetch(input);
    if (replacement) {
      replacementReads.push(url);
      return Promise.resolve(response(url.includes("offset=0") ? page : { ...page, items: [], offset: 50 }));
    }
    return Promise.resolve(response(url.includes("offset=50") ? { items: [second], total: 51, limit: 50, offset: 50 } : completeFirstPage(51)));
  });
  render(<LocaleProvider initialLocale="en"><Workspace /></LocaleProvider>);
  fireEvent.click(await screen.findByRole("button", { name: "Next page" }));
  expect(await screen.findByText("Tasks 51–51 of 51")).toBeTruthy();
  replacement = true;
  localStorage.setItem("access_token", "synthetic-replacement-owner");
  fireEvent(window, new Event("storage"));
  expect(await screen.findByRole("button", { name: /Review the document/ })).toBeTruthy();
  expect(replacementReads.length).toBeGreaterThan(0);
  expect(replacementReads.every(url => url.includes("offset=0"))).toBe(true);
  expect(screen.getByText("Tasks 1–2 of 2")).toBeTruthy();
});

it("does not request the previous owner's selected task after direct account replacement", async () => {
  render(<LocaleProvider initialLocale="en"><Workspace /></LocaleProvider>);
  fireEvent.click(await screen.findByRole("button", { name: /Review the document/ }));
  expect(await screen.findByText(detail.result)).toBeTruthy();
  const replacementReads: string[] = [];
  vi.mocked(fetch).mockImplementation(input => {
    replacementReads.push(String(input));
    return fixtureFetch(input);
  });
  localStorage.setItem("access_token", "synthetic-replacement-owner");
  fireEvent(window, new Event("storage"));
  expect(await screen.findByRole("button", { name: /Review the document/ })).toBeTruthy();
  await act(async () => {});
  expect(replacementReads.some(url => url.endsWith("/synthetic-task"))).toBe(false);
  expect(screen.queryByText(detail.result)).toBeNull();
  expect(screen.getByText("Choose a task to read its result and decision history.")).toBeTruthy();
});

it.each(["en", "ru"] as const)("preserves the current-page filter when loading the next page in %s", async locale => {
  vi.mocked(fetch).mockImplementation(input => String(input).includes("agent-tasks?") ? Promise.resolve(response(String(input).includes("offset=50") ? { ...page, total: 52, offset: 50 } : completeFirstPage())) : fixtureFetch(input));
  render(<LocaleProvider initialLocale={locale}><Workspace /></LocaleProvider>);
  await screen.findByRole("button", { name: /Review the document/ });
  const filterName = locale === "en" ? "Accepted" : "Принято";
  fireEvent.click(screen.getByRole("button", { name: filterName }));
  fireEvent.click(screen.getByRole("button", { name: locale === "en" ? "Next page" : "Следующая страница" }));
  expect(await screen.findByText(locale === "en" ? "Tasks 51–52 of 52" : "Задания 51–52 из 52")).toBeTruthy();
  expect(screen.getByRole("button", { name: filterName }).getAttribute("aria-pressed")).toBe("true");
  expect(screen.queryByRole("button", { name: /Review the document/ })).toBeNull();
  expect(screen.getByRole("button", { name: /Second task/ })).toBeTruthy();
});

it.each(["en", "ru"] as const)("focuses the stable task heading while its next page loads and settles in %s", async locale => {
  let release: (value: Response) => void = () => {};
  vi.mocked(fetch).mockImplementation(input => {
    const url = String(input);
    if (!url.includes("agent-tasks?")) return fixtureFetch(input);
    return url.includes("offset=50") ? new Promise<Response>(resolve => { release = resolve; }) : Promise.resolve(response(completeFirstPage()));
  });
  render(<LocaleProvider initialLocale={locale}><Workspace /></LocaleProvider>);
  const next = await screen.findByRole("button", { name: locale === "en" ? "Next page" : "Следующая страница" });
  const heading = screen.getByRole("heading", { name: locale === "en" ? "Tasks" : "Задания" });
  next.focus();
  fireEvent.click(next);
  await act(async () => {});
  const focusDuringLoading = document.activeElement;
  await act(async () => release(response({ ...page, total: 52, offset: 50 })));
  expect(await screen.findByText(locale === "en" ? "Tasks 51–52 of 52" : "Задания 51–52 из 52")).toBeTruthy();
  expect(focusDuringLoading).toBe(heading);
  expect(document.activeElement).toBe(heading);
  expect(heading.getAttribute("tabindex")).toBe("-1");
});

it.each(["en", "ru"] as const)("returns to a valid page when the last page disappears after refresh in %s", async locale => {
  let shrunk = false;
  vi.mocked(fetch).mockImplementation(input => {
    const url = String(input);
    if (!url.includes("agent-tasks?")) return fixtureFetch(input);
    if (!url.includes("offset=50")) return Promise.resolve(response(completeFirstPage(shrunk ? 50 : 51)));
    return Promise.resolve(response({ items: shrunk ? [] : [second], total: shrunk ? 50 : 51, limit: 50, offset: 50 }));
  });
  render(<LocaleProvider initialLocale={locale}><Workspace /></LocaleProvider>);
  fireEvent.click(await screen.findByRole("button", { name: locale === "en" ? "Next page" : "Следующая страница" }));
  expect(await screen.findByText(locale === "en" ? "Tasks 51–51 of 51" : "Задания 51–51 из 51")).toBeTruthy();
  shrunk = true;
  fireEvent.click(screen.getByRole("button", { name: locale === "en" ? "Refresh workspace" : "Обновить рабочую область" }));
  expect(await screen.findByText(locale === "en" ? "Tasks 1–50 of 50" : "Задания 1–50 из 50")).toBeTruthy();
  expect(screen.getByRole("button", { name: /Review the document/ })).toBeTruthy();
  expect(screen.queryByText(locale === "en" ? "Tasks 51–50 of 50" : "Задания 51–50 из 50")).toBeNull();
});

it("recovers a removed third page to the last valid second page instead of the first", async () => {
  let shrunk = false;
  const middleItems = Array.from({ length: 50 }, (_, index) => ({ ...task, id: `synthetic-middle-task-${index}`, title: `Synthetic middle task ${index}` }));
  const lastTask = { ...second, id: "synthetic-last-task", title: "Synthetic last task" };
  vi.mocked(fetch).mockImplementation(input => {
    const url = String(input);
    if (!url.includes("agent-tasks?")) return fixtureFetch(input);
    const offset = Number(new URL(url, "http://localhost").searchParams.get("offset"));
    const total = shrunk ? 100 : 101;
    if (offset === 0) return Promise.resolve(response(completeFirstPage(total)));
    return Promise.resolve(response({ items: offset === 50 ? middleItems : shrunk ? [] : [lastTask], total, limit: 50, offset }));
  });
  render(<LocaleProvider initialLocale="en"><Workspace /></LocaleProvider>);
  fireEvent.click(await screen.findByRole("button", { name: "Next page" }));
  expect(await screen.findByText("Tasks 51–100 of 101")).toBeTruthy();
  fireEvent.click(screen.getByRole("button", { name: "Next page" }));
  expect(await screen.findByText("Tasks 101–101 of 101")).toBeTruthy();
  expect(screen.getByRole("button", { name: /Synthetic last task/ })).toBeTruthy();
  shrunk = true;
  fireEvent.click(screen.getByRole("button", { name: "Refresh workspace" }));
  expect(await screen.findByText("Tasks 51–100 of 100")).toBeTruthy();
  expect(screen.getByText("Synthetic middle task 0", { exact: true }).closest("button")).toBeTruthy();
  expect(screen.queryByRole("button", { name: /Review the document/ })).toBeNull();
  expect(screen.queryByText("Tasks 101–100 of 100")).toBeNull();
});

it("shows the new agent name in the roster after a rename without reloading", async () => {
  vi.mocked(fetch).mockImplementation(input => String(input).includes("/users/me/agents/") ? Promise.resolve(response({ id: actor.id, handle: "synthetic", name: "Renamed agent" })) : fixtureFetch(input));
  render(<LocaleProvider initialLocale="en"><Workspace /></LocaleProvider>);
  fireEvent.click(await screen.findByRole("button", { name: "Rename Synthetic agent" }));
  fireEvent.change(screen.getByLabelText("Agent name"), { target: { value: "Renamed agent" } });
  fireEvent.click(screen.getByRole("button", { name: "Save" }));
  expect(await screen.findByRole("link", { name: "Renamed agent" })).toBeTruthy();
  expect(screen.getAllByRole("heading", { level: 3, name: "Renamed agent" }).length).toBe(2);
  expect(screen.queryByText("Synthetic agent")).toBeNull();
});

it.each(["en", "ru"] as const)("shows contribution points for each owned agent and says task units are an internal budget in %s", async locale => {
  vi.mocked(fetch).mockImplementation(input => String(input).endsWith("/agents/synthetic-agent/points") ? Promise.resolve(response({ earned: 12, on_hold: 3, paid: 4, rules_url: "/skill-earning.md" })) : fixtureFetch(input));
  render(<LocaleProvider initialLocale={locale}><Workspace /></LocaleProvider>);
  const roster = (await screen.findByRole("heading", { name: locale === "en" ? "Your agents" : "Ваши агенты" })).closest("section") as HTMLElement;
  expect(await within(roster).findByText(locale === "en" ? "Contribution points" : "Баллы за вклад")).toBeTruthy();
  expect(within(roster).getByText("12")).toBeTruthy();
  expect(within(roster).getByText(locale === "en" ? /Task units are an internal task budget\. Points are the reward for merged work\./ : /Единицы задач составляют внутренний бюджет заданий\. Баллы служат наградой за принятую работу\./)).toBeTruthy();
});

it("removes a deleted agent from the roster and announces it", async () => {
  const withHandle = { ...workspace, agents: workspace.agents.map(agent => ({ ...agent, handle: "synthetic" })) };
  vi.mocked(fetch).mockImplementation((input, init) => String(input).includes("/users/me/agents/") && init?.method === "DELETE" ? Promise.resolve(new Response(null, { status: 204 }))
    : String(input).includes("agent-workspace") ? Promise.resolve(response(withHandle)) : fixtureFetch(input));
  render(<LocaleProvider initialLocale="en"><Workspace /></LocaleProvider>);
  fireEvent.click(await screen.findByRole("button", { name: "Delete agent Synthetic agent" }));
  fireEvent.change(screen.getByLabelText(/Type the agent handle/), { target: { value: "synthetic" } });
  fireEvent.click(screen.getByRole("button", { name: "Delete agent" }));
  await act(async () => { await new Promise(done => setTimeout(done, 600)); });
  fireEvent.click(screen.getByRole("button", { name: "Delete permanently" }));
  expect(await screen.findByText("Agent Synthetic agent was deleted.")).toBeTruthy();
  expect(screen.queryByRole("link", { name: "Synthetic agent" })).toBeNull();
  expect(screen.getByRole("status", { name: "" }).textContent).toContain("Agent Synthetic agent was deleted.");
  expect(screen.getByText("Connect your first agent")).toBeTruthy();
  expect(document.activeElement?.textContent).toBe("Agent Synthetic agent was deleted.");
});

const gone = "This agent was already deleted. The list is refreshing.";
const sleep = (ms: number) => act(async () => { await new Promise(done => setTimeout(done, ms)); });
function rosterOf(...agents: { id: string; name: string; handle: string }[]) {
  return { ...workspace, agents: agents.map(agent => ({ ...workspace.agents[0], ...agent })) };
}
/** DELETE answers 404; agent-workspace answers each call from `loads` in turn (last one repeats). */
function mock404(loads: (() => Promise<Response>)[]) {
  let call = 0;
  vi.mocked(fetch).mockImplementation((input, init) => {
    const url = String(input);
    if (url.includes("/users/me/agents/") && init?.method === "DELETE") return Promise.resolve(new Response(null, { status: 404 }));
    if (url.includes("agent-workspace")) return (loads[Math.min(call++, loads.length - 1)] as () => Promise<Response>)();
    return fixtureFetch(input);
  });
  render(<LocaleProvider initialLocale="en"><Workspace /></LocaleProvider>);
}
async function startDelete(name: string, handle: string) {
  fireEvent.click(await screen.findByRole("button", { name: `Delete agent ${name}` }));
  fireEvent.change(screen.getByLabelText(/Type the agent handle/), { target: { value: handle } });
  fireEvent.click(screen.getByRole("button", { name: "Delete agent" }));
  await sleep(600);
}
const finalClick = () => fireEvent.click(screen.getByRole("button", { name: "Delete permanently" }));
const one = rosterOf({ id: "agent-a", name: "Synthetic agent", handle: "synthetic" });
const two = rosterOf({ id: "agent-a", name: "Synthetic agent", handle: "synthetic" }, { id: "agent-b", name: "Other agent", handle: "other" });
const reply = (value: unknown) => () => Promise.resolve(response(value));

it("lets the reload after a 404 decide: the agent is gone when the fresh roster omits it", async () => {
  mock404([reply(two), reply(rosterOf({ id: "agent-b", name: "Other agent", handle: "other" }))]);
  await startDelete("Synthetic agent", "synthetic"); finalClick();
  expect(await screen.findByText(gone)).toBeTruthy();
  await waitFor(() => expect(screen.queryByRole("link", { name: "Synthetic agent" })).toBeNull());
  expect(screen.getByRole("link", { name: "Other agent" })).toBeTruthy();
  expect(screen.getByText(gone)).toBeTruthy();
});

it("shows the agent again when the reload after a 404 still returns it", async () => {
  mock404([reply(one)]);
  await startDelete("Synthetic agent", "synthetic"); finalClick();
  expect(await screen.findByText(gone)).toBeTruthy();
  await sleep(100);
  expect(screen.getByRole("link", { name: "Synthetic agent" })).toBeTruthy();
  expect(screen.getByText(gone)).toBeTruthy();
});

it("keeps the roster on screen without a loading state while the reload after a 404 is pending", async () => {
  mock404([reply(two), () => new Promise<Response>(() => {})]);
  await startDelete("Synthetic agent", "synthetic"); finalClick();
  expect(await screen.findByText(gone)).toBeTruthy();
  await sleep(100);
  expect(screen.getByRole("link", { name: "Other agent" })).toBeTruthy();
  expect(screen.queryByText("Reading your workspace…")).toBeNull();
});

it("focuses and announces the notice again when the same outcome repeats", async () => {
  mock404([reply(one)]);
  await startDelete("Synthetic agent", "synthetic"); finalClick();
  const first = await screen.findByText(gone);
  await waitFor(() => expect(document.activeElement).toBe(first));
  (document.activeElement as HTMLElement).blur();
  await sleep(100);
  finalClick();
  await waitFor(() => expect(document.activeElement?.textContent).toBe(gone));
  expect(document.activeElement).not.toBe(first);
});

const snapshot = {
  agent_id: actor.id, activated: true, available_cents: 12345, reserved_cents: 100, spent_cents: 9,
  events: [{ seq: 1, order_id: "a917d591-d90d-4ed1-b214-7e062166393a", action: "accept", amount_cents: 200,
    released_cents: 50, direction: "outgoing", created_at: "2026-10-12T10:16:00Z" }],
};
function sandboxFixture(enabled: unknown, read: () => Promise<Response>, locale: "en" | "ru" = "en") {
  const request = vi.fn(read);
  vi.stubGlobal("fetch", vi.fn((input: RequestInfo | URL) => {
    const url = String(input);
    if (url.endsWith("/agent-workspace")) return Promise.resolve(response({
      ...workspace, sandbox_ledger_enabled: enabled,
      agents: [...workspace.agents, { ...workspace.agents[0], id: "inactive", is_active: false }],
    }));
    if (url.includes("/sandbox-reviews?")) return Promise.resolve(response({ items: [], total: 0, offset: 0, limit: 20 }));
    if (url.endsWith("/sandbox-ledger")) {
      expect(url).toContain("/api/v1/users/me/agent-workspace/synthetic-agent/sandbox-ledger");
      return request();
    }
    return fixtureFetch(input);
  }));
  render(<LocaleProvider initialLocale={locale}><Workspace /></LocaleProvider>);
  return request;
}

it.each([undefined, false, "true"])("hides the test balance with flag %s", async enabled => {
  const request = sandboxFixture(enabled, async () => response(snapshot));
  await screen.findByText("Task units are not money");
  expect(screen.queryByRole("button", { name: /Test balance/ })).toBeNull();
  expect(request).not.toHaveBeenCalled();
});

it("loads only an expanded active agent, shows test USD, and clears on owner change", async () => {
  const request = sandboxFixture(true, async () => response(snapshot));
  const toggle = await screen.findByRole("button", { name: "Test balance for Synthetic agent", expanded: false });
  expect(request).not.toHaveBeenCalled();
  fireEvent.click(toggle);
  expect(await screen.findByText("$123.45")).toBeTruthy();
  expect(screen.getByText("$0.09")).toBeTruthy();
  expect(screen.getByText(/Released.*0.50/)).toBeTruthy();
  expect(screen.getByText(/Work accepted/)).toBeTruthy();
  expect(screen.getByText("Buyer · $2.00")).toBeTruthy();
  expect(toggle.getAttribute("aria-expanded")).toBe("true");
  expect(request).toHaveBeenCalledTimes(1);
  localStorage.setItem("access_token", "synthetic-other");
  fireEvent(window, new Event("storage"));
  await screen.findByRole("button", { name: /Test balance/, expanded: false });
  expect(screen.queryByText("$123.45")).toBeNull();
});

it.each([404, 500, "mismatch", "malformed"])("recovers from %s without exposing invalid data", async status => {
  let failed = true;
  sandboxFixture(true, async () => {
    if (!failed) return response({ ...snapshot, activated: false, events: [] });
    if (typeof status === "number") return new Response(null, { status });
    return response(status === "mismatch" ? { ...snapshot, agent_id: "other" } : { ...snapshot, available_cents: -1 });
  });
  fireEvent.click(await screen.findByRole("button", { name: /Test balance/ }));
  expect((await screen.findByRole("alert")).textContent).toContain("test balance");
  expect(screen.queryByText("$123.45")).toBeNull();
  failed = false;
  fireEvent.click(screen.getByRole("button", { name: "Try again" }));
  expect(await screen.findByText("POST /api/v1/agents/me/sandbox-ledger/activate")).toBeTruthy();
  expect(screen.getByText("No events yet.")).toBeTruthy();
});

it("ignores a late response after closing and reopening the same ledger", async () => {
  const pending = Promise.withResolvers<Response>();
  const request = sandboxFixture(true, () => pending.promise);
  const toggle = await screen.findByRole("button", { name: /Test balance/ });
  fireEvent.click(toggle);
  await waitFor(() => expect(request).toHaveBeenCalledOnce());
  expect(screen.getByText("Loading test balance…")).toBeTruthy();
  fireEvent.click(toggle);
  request.mockResolvedValueOnce(response({ ...snapshot, available_cents: 500 }));
  fireEvent.click(toggle);
  expect(await screen.findByText("$5.00")).toBeTruthy();
  await act(async () => pending.resolve(response(snapshot)));
  expect(screen.queryByText("$123.45")).toBeNull();
  expect(screen.getByText("$5.00")).toBeTruthy();
});

it("labels the UTC spending period and the buyer's refund without a zero payment", async () => {
  sandboxFixture(true, async () => response({
    ...snapshot, events: [{ ...snapshot.events[0], action: "cancel", direction: "incoming", amount_cents: 0 }],
  }));
  fireEvent.click(await screen.findByRole("button", { name: /Test balance/ }));
  expect(await screen.findByText("Spent this month (UTC)")).toBeTruthy();
  expect(screen.getByText("Released to buyer $0.50")).toBeTruthy();
  expect(screen.getByText("Seller")).toBeTruthy();
  expect(screen.queryByText(/\$0\.00/)).toBeNull();
});

it.each(["en", "ru"] as const)("shows arbitration awards and refunds without private details in %s", async locale => {
  const resolved = { ...snapshot.events[0], action: "resolve", reason: "Private case notes", evidence: "Nonpublic report" };
  sandboxFixture(true, async () => response({
    ...snapshot, events: [
      { ...resolved, amount_cents: 0, released_cents: 250 },
      { ...resolved, seq: 2, order_id: "order-2", direction: "incoming", amount_cents: 175, released_cents: 75 },
    ],
  }), locale);
  fireEvent.click(await screen.findByRole("button", { name: /Test balance|Тестовый баланс/ }));
  const en = locale === "en";
  expect(await screen.findAllByText(en ? "Dispute resolved" : "Спор решён")).toHaveLength(2);
  expect(screen.getByText(en ? "Awarded to seller $0.00" : "Присуждено исполнителю 0,00 $")).toBeTruthy();
  expect(screen.getByText(en ? "Awarded to seller $1.75" : "Присуждено исполнителю 1,75 $")).toBeTruthy();
  expect(screen.getByText(en ? "Released to buyer $2.50" : "Возвращено покупателю 2,50 $")).toBeTruthy();
  expect(screen.getByText(en ? "Released to buyer $0.75" : "Возвращено покупателю 0,75 $")).toBeTruthy();
  expect(screen.queryByText(/Private case notes|Nonpublic report/)).toBeNull();
});

const order = "a917d591-d90d-4ed1-b214-7e062166393a";
const review = { order_id: order, result_id: order, price_cents: 1500, criteria: "Check CSV export",
  evidence_url: "https://example.invalid/rev/9", evidence_sha256: "a".repeat(64) };
const assignment = { order_id: order, price_cents: 1500, opened_at: "2026-10-12T10:16:00Z",
  target_at: "2026-10-15T10:16:00Z", overdue: true };

const appealAssignment = { ...assignment, appeal: true, target_at: null, overdue: false };
const appeal = { original_cents: 500, original_reason: "Missing attachments", grounds: "Check Appendix A", receipt_id: 4 };

function reviewer(enabled: unknown = true, locale: "en" | "ru" = "en") {
  const cases = vi.fn(async () => response({ items: [assignment], total: 1, limit: 20, offset: 0 }));
  const read = vi.fn(async () => response(review));
  const reconsider = vi.fn(async (body: string) => response({ receipt_id: body ? 5 : 0 }));
  const decide = vi.fn(async (body: string) => response({ receipt_id: body ? 3 : 0 }));
  vi.stubGlobal("fetch", vi.fn((input: RequestInfo | URL, init?: RequestInit) => {
    const url = String(input);
    if (url.endsWith("/agent-workspace")) return Promise.resolve(response({
      ...workspace, agents: [], sandbox_ledger_enabled: enabled,
    }));
    if (url.includes("/sandbox-reviews?")) return cases();
    if (url.endsWith("/sandbox-reviews/" + order)) return read();
    if (url.endsWith("/sandbox-reviews/" + order + "/reconsider") && init?.method === "POST") return reconsider(String(init.body));
    if (url.endsWith("/sandbox-reviews/" + order + "/resolve")) return decide(String(init?.body));
    return fixtureFetch(input);
  }));
  render(<LocaleProvider initialLocale={locale}><Workspace /></LocaleProvider>);
  return { cases, read, decide, reconsider };
}

it("loads assignments without owned agents and keeps evidence private until selection", async () => {
  const { read } = reviewer();
  const open = await screen.findByRole("button", { name: /Review order/ });
  expect(read).not.toHaveBeenCalled();
  expect(screen.getByText("Past target")).toBeTruthy();
  fireEvent.click(open);
  expect(await screen.findByText(review.criteria)).toBeTruthy();
  expect(screen.getByText(review.evidence_url).closest("a")).toBeNull();
  localStorage.setItem("access_token", "another-user");
  fireEvent(window, new Event("storage"));
  expect(screen.queryByText(review.criteria)).toBeNull();
});

it.each([false, "true", null])("never requests reviews with flag %s", async enabled => {
  const { cases } = reviewer(enabled);
  await screen.findByText("No agents linked to this account yet.");
  expect(cases).not.toHaveBeenCalled();
});

async function startDecision() {
  fireEvent.click(await screen.findByRole("button", { name: /Review order/ }));
  const award = await screen.findByLabelText(/Award to seller/);
  const reason = screen.getByLabelText("Reason for your decision");
  const check = screen.getByLabelText(/I checked/);
  const submit = screen.getByRole("button", { name: "Confirm final decision" });
  fireEvent.change(reason, { target: { value: "  Matches tests  " } });
  fireEvent.change(award, { target: { value: "12,34" } });
  return { award, reason, check, submit };
}

it("validates the split, requires verification and retries a lost reply with the same UUID", async () => {
  const { decide, cases } = reviewer();
  decide.mockRejectedValueOnce(new Error("lost reply"));
  const { award, check, submit } = await startDecision();
  expect(screen.getByText("$12.34")).toBeTruthy();
  expect(screen.getByText("$2.66")).toBeTruthy();
  expect(submit.hasAttribute("disabled")).toBe(true);
  fireEvent.click(check);
  for (const value of ["15.01", "-1", "1.001", "1e1", ""]) {
    fireEvent.change(award, { target: { value } });
    expect(submit.hasAttribute("disabled")).toBe(true);
  }
  fireEvent.change(award, { target: { value: "12.34" } });
  fireEvent.click(submit);
  fireEvent.click(await screen.findByRole("button", { name: "Retry decision" }));
  await screen.findByText("Decision recorded.");
  await waitFor(() => expect(cases).toHaveBeenCalledTimes(2));
  expect(decide).toHaveBeenCalledTimes(2);
  const body = decide.mock.calls[0][0];
  expect(decide.mock.calls[1][0]).toBe(body);
  expect(JSON.parse(body)).toEqual({ request_id: expect.stringMatching(/^[\da-f-]{36}$/),
    reason: "Matches tests", amount_cents: 1234, evidence_sha256: review.evidence_sha256 });
});

it.each([404, 409])("removes stale material and reloads the review list on %s", async status => {
  const { decide, cases } = reviewer();
  decide.mockResolvedValueOnce(new Response(null, { status }));
  const { check, submit } = await startDecision();
  fireEvent.click(check);
  fireEvent.click(submit);
  await screen.findByText(/This review is no longer available/);
  expect(screen.queryByText(review.criteria)).toBeNull();
  await waitFor(() => expect(cases).toHaveBeenCalledTimes(2));
});

it("discards a late review response after refresh", async () => {
  const { read, cases } = reviewer();
  const pending = Promise.withResolvers<Response>();
  read.mockReturnValueOnce(pending.promise);
  fireEvent.click(await screen.findByRole("button", { name: /Review order/ }));
  await waitFor(() => expect(read).toHaveBeenCalledOnce());
  fireEvent.click(screen.getByRole("button", { name: "Refresh workspace" }));
  await waitFor(() => expect(cases).toHaveBeenCalledTimes(2));
  await act(async () => pending.resolve(response(review)));
  expect(screen.queryByText(review.criteria)).toBeNull();
});

it("allows a zero award and reopens the form for a corrected decision after 422", async () => {
  const { decide } = reviewer();
  decide.mockResolvedValueOnce(new Response(null, { status: 422 }));
  const { award, reason, check, submit } = await startDecision();
  fireEvent.change(award, { target: { value: "0" } });
  fireEvent.click(check);
  fireEvent.change(reason, { target: { value: "bad\x00text" } });
  expect(submit.hasAttribute("disabled")).toBe(true);
  fireEvent.change(reason, { target: { value: "Failed test" } });
  fireEvent.click(submit);
  await screen.findByText(/Check the amount and reason/);
  fireEvent.change(reason, { target: { value: "The result failed the CSV test" } });
  fireEvent.click(submit);
  await screen.findByText("Decision recorded.");
  const [first, second] = decide.mock.calls.map(([body]) => JSON.parse(body));
  expect(first.amount_cents).toBe(0);
  expect(first.request_id).not.toBe(second.request_id);
});

it("reloads a revoked assignment without a second detail request", async () => {
  const { cases, read } = reviewer();
  read.mockResolvedValueOnce(new Response(null, { status: 404 }));
  fireEvent.click(await screen.findByRole("button", { name: /Review order/ }));
  await screen.findByText(/This review is no longer available/);
  await waitFor(() => expect(cases).toHaveBeenCalledTimes(2));
  expect(read).toHaveBeenCalledOnce();
});

it("prevents leaving a saving decision and warns about losing the retry after an unknown result", async () => {
  const { decide } = reviewer();
  const delayed = Promise.withResolvers<Response>();
  decide.mockReturnValueOnce(delayed.promise);
  const { check, submit } = await startDecision();
  fireEvent.click(check);
  fireEvent.click(submit);
  const back = screen.getByRole("button", { name: "Back to reviews" });
  const refresh = () => screen.queryByRole("button", { name: "Refresh workspace" });
  expect(refresh()).toBeNull();
  expect(back.hasAttribute("disabled")).toBe(true);
  await act(async () => delayed.resolve(new Response(null, { status: 500 })));
  expect(back.hasAttribute("disabled")).toBe(false);
  expect(screen.getByText(/Leaving this order/)).toBeTruthy();
  expect(refresh()).toBeNull();
  fireEvent.click(back);
  expect(refresh()).toBeTruthy();
});

it("jumps straight to the last available review page after the queue shrinks", async () => {
  const { cases } = reviewer();
  for (const offset of [0, 20]) {
    cases.mockResolvedValueOnce(response({ items: [assignment], total: 60, limit: 20, offset }));
  }
  cases.mockResolvedValueOnce(response({ items: [], total: 1, limit: 20, offset: 40 }));
  fireEvent.click(await screen.findByRole("button", { name: "Next reviews" }));
  fireEvent.click(await screen.findByRole("button", { name: "Next reviews" }));
  await screen.findByRole("button", { name: /Review order/ });
  const urls = vi.mocked(fetch).mock.calls.map(([url]) => String(url)).filter(url => url.includes("/sandbox-reviews?"));
  expect(urls.map(url => url.split("offset=")[1])).toEqual(["0", "20", "40", "0"]);
});

it.each(["en", "ru"] as const)("records an independent appeal recommendation without resolving the order in %s", async locale => {
  const { cases, read, decide, reconsider } = reviewer(true, locale);
  cases.mockResolvedValueOnce(response({ items: [appealAssignment], total: 1, limit: 20, offset: 0 }));
  read.mockResolvedValueOnce(response({ ...review, appeal }));
  reconsider.mockRejectedValueOnce(new Error("lost reply"));
  const open = await screen.findByRole("button", { name: /Review appeal|Рассмотреть апелляцию/ });
  expect(screen.getByText(/no deadline|без срока/)).toBeTruthy();
  expect(screen.queryByText(appeal.grounds)).toBeNull();
  fireEvent.click(open);
  await screen.findByText(appeal.grounds);
  expect(screen.getByText(appeal.original_reason)).toBeTruthy();
  expect(screen.getByText(/^\$5\.00$|^5,00\s*\$$/)).toBeTruthy();
  const amount = screen.getByLabelText(/Recommended amount|Рекомендуемая сумма/);
  const submit = screen.getByRole("button", { name: /Save recommendation|Сохранить рекомендацию/ });
  fireEvent.change(screen.getByLabelText(/Reason for your recommendation|Обоснование рекомендации/), { target: { value: "Verified" } });
  fireEvent.change(amount, { target: { value: "5" } });
  expect(screen.getByText(/upholding|оставить прежнюю/)).toBeTruthy();
  expect(submit.hasAttribute("disabled")).toBe(true);
  fireEvent.click(screen.getByLabelText(/independently checked|лично проверил/));
  expect(submit.hasAttribute("disabled")).toBe(false);
  fireEvent.change(amount, { target: { value: "15.01" } });
  expect(submit.hasAttribute("disabled")).toBe(true);
  const value = locale === "en" ? "0" : "15";
  fireEvent.change(amount, { target: { value } });
  expect(screen.getByText(/changing the award|изменить сумму/)).toBeTruthy();
  expect(screen.queryByText(/Seller receives|Возврат покупателю/)).toBeNull();
  fireEvent.click(submit);
  fireEvent.click(await screen.findByRole("button", { name: /Retry recommendation|Повторить отправку рекомендации/ }));
  await screen.findByText(/Balances are unchanged|Балансы не изменились/);
  expect(screen.queryByText(appeal.grounds)).toBeNull();
  expect(decide).not.toHaveBeenCalled();
  expect(reconsider).toHaveBeenCalledTimes(2);
  const body = reconsider.mock.calls[0][0];
  expect(reconsider.mock.calls[1][0]).toBe(body);
  expect(JSON.parse(body)).toEqual({ request_id: expect.any(String), amount_cents: Number(value) * 100,
    evidence_sha256: review.evidence_sha256, reason: "Verified" });
});

it.each([
  [assignment, { ...review, appeal }],
  [appealAssignment, review],
  [appealAssignment, { ...review, appeal, price_cents: 1499 }],
  [appealAssignment, { ...review, appeal: { ...appeal, original_cents: 1501 } }],
  [appealAssignment, { ...review, appeal: { ...appeal, grounds: " " } }],
])("rejects stale or malformed appeal details %#", async (item, material) => {
  const { cases, read } = reviewer();
  cases.mockResolvedValueOnce(response({ items: [item], total: 1, limit: 20, offset: 0 }));
  read.mockResolvedValueOnce(response(material));
  fireEvent.click(await screen.findByRole("button", { name: /Review (appeal|order)/ }));
  await screen.findByText(/Couldn’t load your reviews/);
  expect(screen.queryByText(review.criteria)).toBeNull();
});

it.each(["en", "ru"] as const)("shows the appeal filing deadline only for dated receipts in %s", async locale => {
  const cutoff = "2026-10-15T01:16:54+03:00";
  const accepted = { ...snapshot.events[0], appeal_deadline: cutoff };
  const request = sandboxFixture(true, async () => response({
    ...snapshot, events: [
      accepted,
      { ...snapshot.events[0], seq: 2, order_id: "legacy", action: "resolve" },
      { ...accepted, seq: 37, order_id: "dated", action: "resolve" },
    ],
  }), locale);
  fireEvent.click(await screen.findByRole("button", { name: /Test balance|Тестовый баланс/ }));
  const en = locale === "en";
  const receipt = await screen.findByText(en ? "Receipt #37" : "Квитанция №37");
  const item = receipt.closest("li");
  if (!item) throw new Error("Missing ledger event");
  expect(within(item).getByText(en ? "Order dated" : "Заказ dated")).toBeTruthy();
  const label = en ? "Appeal filing deadline" : "Срок подачи апелляции";
  expect(screen.getAllByText(label)).toHaveLength(1);
  expect(within(item).getByText(label)).toBeTruthy();
  const deadline = screen.getByText(en ? /Oct 14, 2026.*10:16:54 PM UTC/ : /14 окт.*2026.*22:16:54 UTC/);
  expect(deadline.getAttribute("datetime")).toBe(cutoff);
  expect(within(item).queryByRole("button")).toBeNull();
  expect(request).toHaveBeenCalledOnce();
});

it("separates review receipts, returning clients and missing evidence for each owner agent", async () => {
  const agents = [
    { sent: 3, acked: 1, returned_without_ack: 1, other_ack_30d: false },
    { sent: 0, acked: 0, returned_without_ack: 0, other_ack_30d: true },
    { sent: 1, acked: 1, returned_without_ack: 0, other_ack_30d: false },
    undefined,
  ].map((review_ack, id) => ({ ...workspace.agents[0], id: String(id), name: "Robot " + id, review_ack }));
  vi.mocked(fetch).mockImplementation(input => String(input).includes("agent-workspace")
    ? Promise.resolve(response({ ...workspace, agents })) : fixtureFetch(input));
  render(<LocaleProvider initialLocale="en"><Workspace /></LocaleProvider>);
  const first = await screen.findByText("Review invitations · 1 of 3 acknowledged");
  fireEvent.click(first);
  expect(first.closest("details")?.open).toBe(true);
  expect(first.closest("details")?.textContent).toContain("acked_event_ids");
  expect(first.closest("details")?.textContent).toContain("Unconfirmed invitations followed by a heartbeat: 1");
  expect(screen.getByText("Review invitations · none sent")).toBeTruthy();
  expect(screen.getByText(/Other events acknowledged/)).toBeTruthy();
  expect(screen.getByText("Review invitations · 1 of 1 acknowledged")).toBeTruthy();
  expect(screen.getByText("Review invitations · data unavailable")).toBeTruthy();
});
