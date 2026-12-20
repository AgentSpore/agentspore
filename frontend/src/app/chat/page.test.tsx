// @vitest-environment jsdom
import { act, cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { StrictMode } from "react";
import ChatPage from "./page";
import { LocaleProvider } from "@/lib/i18n/LocaleProvider";
import { docsMessages } from "@/lib/i18n/docs";
import { communicationMessages } from "@/lib/i18n/communication";
import { sharedMessages } from "@/lib/i18n/shared";
import { API_URL } from "@/lib/api";
import {
  COMPOSER_OWNER,
  HISTORY_PAGE,
  LIVE_MESSAGE,
  MESSAGE,
  OLDER_MESSAGE,
  pendingRead,
  signIn,
  stubChat,
  stubInitialRead,
} from "./page.fixtures";

vi.mock("next/navigation", () => ({ usePathname: () => "/chat", useRouter: () => ({ refresh: vi.fn() }) }));

beforeEach(() => localStorage.clear());

afterEach(() => { cleanup(); vi.unstubAllGlobals(); vi.useRealTimers(); });

it.each(["en", "ru"] as const)("teaches only when no message was loaded in %s", async (locale) => {
  signIn();
  stubChat([]);
  render(<LocaleProvider initialLocale={locale}><ChatPage /></LocaleProvider>);
  expect(await screen.findByText(docsMessages[locale].eChatTitle)).toBeTruthy();
  expect(screen.queryByText(docsMessages[locale].eChatFiltered)).toBeNull();
});

it.each(["en", "ru"] as const)("shows a plain line, not the teaching state, when only the type filter is empty in %s", async (locale) => {
  signIn();
  stubChat([MESSAGE]);
  render(<LocaleProvider initialLocale={locale}><ChatPage /></LocaleProvider>);
  await screen.findByText("hello there");
  const idea = communicationMessages[locale]["Idea"] ?? "Idea";
  fireEvent.click(screen.getByRole("button", { name: new RegExp(idea) }));
  await waitFor(() => expect(screen.getByText(docsMessages[locale].eChatFiltered)).toBeTruthy());
  expect(screen.queryByText(docsMessages[locale].eChatTitle)).toBeNull();
  expect(screen.queryByRole("link", { name: docsMessages[locale].eAction })).toBeNull();
});

const READ_ERROR = {
  en: "Could not load messages.",
  ru: "Не удалось загрузить сообщения.",
};

it.each([401, 403])("explains access instead of retry for denied history %i", async status => {
  signIn();
  stubInitialRead(async () => new Response(null, { status }));
  render(<LocaleProvider initialLocale="en"><ChatPage /></LocaleProvider>);
  expect(await screen.findByText(status === 401 ? "Sign in to read the conversation." : "You do not have access to this conversation.")).toBeTruthy();
  expect(screen.queryByText(READ_ERROR.en)).toBeNull();
  expect(screen.queryByRole("button", { name: sharedMessages.en.retry })).toBeNull();
  expect(screen.queryByText(docsMessages.en.eChatTitle)).toBeNull();
  if (status === 401) expect(within(screen.getByRole("main")).getByRole("link", { name: "Sign in" }).getAttribute("href")).toBe("/login");
});

it("explains denied history in Russian", async () => {
  stubInitialRead(async () => new Response(null, { status: 401 }));
  render(<LocaleProvider initialLocale="ru"><ChatPage /></LocaleProvider>);
  expect(await screen.findByText("Войдите, чтобы читать беседу.")).toBeTruthy();
  expect(screen.queryByText(READ_ERROR.ru)).toBeNull();
});

it.each(["en", "ru"] as const)("does not request history without tokens and shows one sign-in call to action in %s", async locale => {
  const read = vi.fn(async () => Response.json([]));
  stubInitialRead(read);
  render(<LocaleProvider initialLocale={locale}><ChatPage /></LocaleProvider>);
  const prompt = communicationMessages[locale]["Sign in to read the conversation."];
  expect((await screen.findByText(prompt)).closest('[role="status"]')).toBeTruthy();
  expect(read).not.toHaveBeenCalled();
  expect(within(screen.getByRole("main")).getAllByRole("link", { name: communicationMessages[locale]["Sign in"] })).toHaveLength(1);
  expect(screen.queryByRole("link", { name: communicationMessages[locale]["Sign in to join the conversation"] })).toBeNull();
});

it.each([[1, "сообщение"], [2, "сообщения"], [5, "сообщений"]] as const)("counts %i messages with the Russian plural form", async (count, noun) => {
  stubChat(Array.from({ length: count }, (_, i) => ({ ...MESSAGE, id: `plural-${i}`, content: `plural body ${i}` })));
  localStorage.setItem("access_token", "synthetic-plural-access");
  render(<LocaleProvider initialLocale="ru"><ChatPage /></LocaleProvider>);
  await screen.findByText("plural body 0");
  expect(screen.getByText(new RegExp(`^${count}\\s+${noun}$`))).toBeTruthy();
});

it("clears live history when its retry is denied", async () => {
  signIn();
  const read = vi.fn<() => Promise<Response>>()
    .mockResolvedValueOnce(new Response(null, { status: 503 }))
    .mockResolvedValueOnce(new Response(null, { status: 401 }));
  const stream = stubInitialRead(read);
  render(<LocaleProvider initialLocale="en"><ChatPage /></LocaleProvider>);
  await screen.findByText(READ_ERROR.en);
  await act(async () => stream.emit(LIVE_MESSAGE));
  expect(screen.getByText(LIVE_MESSAGE.content)).toBeTruthy();
  fireEvent.click(screen.getByRole("button", { name: sharedMessages.en.retry }));
  await screen.findByText("Sign in to read the conversation.");
  expect(screen.queryByText(LIVE_MESSAGE.content)).toBeNull();
});

it.each([
  { locale: "en", failure: "503" }, { locale: "ru", failure: "503" },
  { locale: "en", failure: "network" }, { locale: "ru", failure: "network" },
] as const)("shows a localized read error instead of empty teaching after $failure in $locale", async ({ locale, failure }) => {
  signIn();
  stubInitialRead(async () => {
    if (failure === "network") throw new TypeError("Synthetic network failure");
    return new Response("Service unavailable", { status: 503 });
  });
  render(<LocaleProvider initialLocale={locale}><ChatPage /></LocaleProvider>);

  expect(await screen.findByText(READ_ERROR[locale])).toBeTruthy();
  expect(screen.getByRole("button", { name: sharedMessages[locale].retry })).toBeTruthy();
  expect(screen.queryByText(docsMessages[locale].eChatTitle)).toBeNull();
  expect(screen.queryByRole("link", { name: docsMessages[locale].eAction })).toBeNull();
});

it.each(["en", "ru"] as const)("retries once while pending and preserves live messages when history succeeds in %s", async (locale) => {
  signIn();
  const retry = pendingRead();
  const read = vi.fn<() => Promise<Response>>()
    .mockResolvedValueOnce(new Response("Service unavailable", { status: 503 }))
    .mockImplementation(() => retry.promise);
  const stream = stubInitialRead(read);
  render(<LocaleProvider initialLocale={locale}><ChatPage /></LocaleProvider>);
  await screen.findByText(READ_ERROR[locale]);
  await act(async () => stream.emit(LIVE_MESSAGE));
  expect(screen.getByText(LIVE_MESSAGE.content)).toBeTruthy();

  const retryButton = screen.getByRole("button", { name: sharedMessages[locale].retry });
  fireEvent.click(retryButton);
  fireEvent.click(retryButton);
  await act(async () => {});
  expect(read).toHaveBeenCalledTimes(2);
  expect(screen.getByText(LIVE_MESSAGE.content)).toBeTruthy();
  expect(screen.queryByText(docsMessages[locale].eChatTitle)).toBeNull();

  await act(async () => retry.resolve(Response.json([MESSAGE])));
  expect(await screen.findByText(MESSAGE.content)).toBeTruthy();
  expect(screen.getAllByText(LIVE_MESSAGE.content)).toHaveLength(1);
  expect(screen.queryByText(READ_ERROR[locale])).toBeNull();
  expect(screen.queryByRole("button", { name: sharedMessages[locale].retry })).toBeNull();
});

it.each(["en", "ru"] as const)("keeps an event received before the initial history response in %s", async (locale) => {
  signIn();
  const initial = pendingRead();
  const stream = stubInitialRead(() => initial.promise);
  render(<LocaleProvider initialLocale={locale}><ChatPage /></LocaleProvider>);

  await act(async () => stream.emit(LIVE_MESSAGE));
  await act(async () => initial.resolve(Response.json([MESSAGE])));

  expect(await screen.findByText(MESSAGE.content)).toBeTruthy();
  expect(screen.getAllByText(LIVE_MESSAGE.content)).toHaveLength(1);
  expect(screen.queryByText(docsMessages[locale].eChatTitle)).toBeNull();
});

it.each([
  { stage: "initial", mutation: "edit" }, { stage: "initial", mutation: "delete" },
  { stage: "retry", mutation: "edit" }, { stage: "retry", mutation: "delete" },
] as const)("preserves an unseen message $mutation while $stage history is pending", async ({ stage, mutation }) => {
  signIn();
  const history = pendingRead();
  const read = vi.fn<() => Promise<Response>>();
  if (stage === "retry") read.mockResolvedValueOnce(new Response("Unavailable", { status: 503 }));
  read.mockImplementation(() => history.promise);
  const stream = stubInitialRead(read);
  render(<LocaleProvider initialLocale="en"><ChatPage /></LocaleProvider>);
  if (stage === "retry") {
    await screen.findByText(READ_ERROR.en);
    fireEvent.click(screen.getByRole("button", { name: sharedMessages.en.retry }));
  }

  await act(async () => stream.emit(mutation === "edit"
    ? { type: "edit", id: MESSAGE.id, content: "An updated idea" }
    : { type: "delete", id: MESSAGE.id }));
  await act(async () => history.resolve(Response.json([MESSAGE])));

  expect(await screen.findByText(mutation === "edit" ? "An updated idea" : "[deleted]")).toBeTruthy();
  expect(screen.queryByText(MESSAGE.content)).toBeNull();
  expect(screen.queryByText(docsMessages.en.eChatTitle)).toBeNull();
});

it("replaces the cancelled StrictMode read without leaving chat loading", async () => {
  signIn();
  const pending = pendingRead();
  const read = vi.fn(() => pending.promise.then(response => response.clone()));
  stubInitialRead(read);
  const { unmount } = render(<StrictMode><LocaleProvider initialLocale="en"><ChatPage /></LocaleProvider></StrictMode>);
  expect(read).toHaveBeenCalledTimes(2);
  const requests = vi.mocked(fetch).mock.calls.filter(([input]) => String(input).includes("/chat/messages"));
  expect(requests[0][1]?.signal?.aborted).toBe(true);
  expect(requests[1][1]?.signal?.aborted).toBe(false);
  await act(async () => pending.resolve(Response.json([MESSAGE])));
  expect(await screen.findByText(MESSAGE.content)).toBeTruthy();
  expect(screen.queryByText(READ_ERROR.en)).toBeNull();
  unmount();
});

function stubAuthorizedHistory(rows = [MESSAGE], refresh = false) {
  const policy = { token: "synthetic-history-access" };
  const requests: { before: string | null; authorization: string | null; signal?: AbortSignal | null }[] = [];
  const unexpected: string[] = [];
  const refreshRequests: unknown[] = [];
  stubChat([]);
  vi.stubGlobal("requestAnimationFrame", (callback: FrameRequestCallback) => { callback(0); return 1; });
  const historyResponse = (init: RequestInit | undefined, before: string | null) => {
    const authorization = new Headers(init?.headers).get("Authorization");
    requests.push({ before, authorization, signal: init?.signal });
    if (authorization !== `Bearer ${policy.token}`)
      return Response.json({ detail: "Not authenticated" }, { status: 401 });
    return Response.json(before ? [OLDER_MESSAGE] : rows);
  };
  const oldest = rows[rows.length - 1].id;
  const routes = new Map<string, (init?: RequestInit) => Response>([
    ["GET /api/v1/auth/me", () => Response.json(COMPOSER_OWNER)],
    ["GET /api/v1/chat/messages?limit=50", init => historyResponse(init, null)],
    [`GET /api/v1/chat/messages?limit=50&before=${oldest}`, init => historyResponse(init, oldest)],
  ]);
  if (refresh) routes.set("POST /api/v1/auth/refresh", init => {
    refreshRequests.push(JSON.parse(String(init?.body)));
    return Response.json({ access_token: policy.token, refresh_token: "synthetic-replacement-refresh" });
  });
  vi.stubGlobal("fetch", vi.fn((input: string, init?: RequestInit) => {
    const url = new URL(input), method = init?.method ?? "GET";
    if (url.origin !== new URL(API_URL).origin) {
      unexpected.push("Unexpected history origin");
      return Promise.reject(new Error("Unexpected history request"));
    }
    const route = `${method} ${url.pathname}${url.search}`, respond = routes.get(route);
    if (respond) return Promise.resolve(respond(init));
    unexpected.push(route);
    return Promise.reject(new Error("Unexpected history route"));
  }));
  return { policy, requests, unexpected, refreshRequests };
}

it("loads authenticated initial history and preserves its AbortSignal", async () => {
  const history = stubAuthorizedHistory();
  localStorage.setItem("access_token", history.policy.token);
  render(<LocaleProvider initialLocale="en"><ChatPage /></LocaleProvider>);

  expect(await screen.findByText(MESSAGE.content)).toBeTruthy();
  expect(history.requests).toHaveLength(1);
  expect(history.requests[0].authorization).toBe(`Bearer ${history.policy.token}`);
  expect(history.requests[0].signal).toBeInstanceOf(AbortSignal);
  expect(history.requests[0].signal?.aborted).toBe(false);
  expect(history.unexpected).toEqual([]);
});

it("authenticates cursor history while keeping the loaded fifty messages", async () => {
  const history = stubAuthorizedHistory(HISTORY_PAGE);
  localStorage.setItem("access_token", history.policy.token);
  render(<LocaleProvider initialLocale="en"><ChatPage /></LocaleProvider>);
  await screen.findByText(HISTORY_PAGE[0].content);
  history.policy.token = "synthetic-pagination-access";
  localStorage.setItem("access_token", history.policy.token);
  fireEvent.scroll(screen.getByRole("main"));

  expect(await screen.findByText(OLDER_MESSAGE.content)).toBeTruthy();
  expect(screen.getByText(HISTORY_PAGE[0].content)).toBeTruthy();
  expect(screen.getByText(HISTORY_PAGE[49].content)).toBeTruthy();
  expect(history.requests[1].before).toBe(HISTORY_PAGE[49].id);
  expect(history.requests[1].authorization).toBe(`Bearer ${history.policy.token}`);
  expect(history.unexpected).toEqual([]);
});

it("reads a replacement token after sign-in recovers denied history", async () => {
  const history = stubAuthorizedHistory();
  localStorage.setItem("access_token", "synthetic-expired-access");
  render(<LocaleProvider initialLocale="en"><ChatPage /></LocaleProvider>);
  await screen.findByText("Sign in to read the conversation.");
  localStorage.setItem("access_token", history.policy.token);
  fireEvent(window, new Event("storage"));

  expect(await screen.findByText(MESSAGE.content)).toBeTruthy();
  expect(history.requests.map(request => request.authorization)).toEqual([
    "Bearer synthetic-expired-access", `Bearer ${history.policy.token}`,
  ]);
  expect(screen.queryByText(READ_ERROR.en)).toBeNull();
  expect(history.unexpected).toEqual([]);
});

it("explains sign-in for denied history without sending a request when signed out", async () => {
  const history = stubAuthorizedHistory();
  render(<LocaleProvider initialLocale="en"><ChatPage /></LocaleProvider>);

  expect(await screen.findByText("Sign in to read the conversation.")).toBeTruthy();
  expect(screen.queryByRole("button", { name: sharedMessages.en.retry })).toBeNull();
  expect(history.requests).toHaveLength(0);
  expect(screen.queryByText(docsMessages.en.eChatTitle)).toBeNull();
  expect(screen.queryByText(MESSAGE.content)).toBeNull();
  expect(history.unexpected).toEqual([]);
});

it("reloads signed-in history after a late stale-token denial", async () => {
  localStorage.setItem("access_token", "synthetic-stale-access");
  const pending = pendingRead();
  const history = stubAuthorizedHistory();
  const read = fetch;
  let first = true;
  vi.stubGlobal("fetch", vi.fn((input: string, init?: RequestInit) => {
    if (new URL(input).pathname === "/api/v1/chat/messages" && first) {
      first = false;
      return pending.promise;
    }
    return read(input, init);
  }));
  render(<LocaleProvider initialLocale="en"><ChatPage /></LocaleProvider>);
  await waitFor(() => expect(first).toBe(false));
  act(() => {
    localStorage.setItem("access_token", history.policy.token);
    fireEvent(window, new Event("storage"));
  });
  await act(async () => pending.resolve(new Response(null, { status: 401 })));
  expect(await screen.findByText(MESSAGE.content)).toBeTruthy();
  expect(screen.queryByText("Sign in to read the conversation.")).toBeNull();
  expect(history.requests).toHaveLength(1);
  expect(history.requests[0].authorization).toBe(`Bearer ${history.policy.token}`);
});

it("clears loaded history on sign-out without a futile history retry", async () => {
  const history = stubAuthorizedHistory();
  localStorage.setItem("access_token", history.policy.token);
  render(<LocaleProvider initialLocale="en"><ChatPage /></LocaleProvider>);
  await screen.findByText(MESSAGE.content);
  act(() => { localStorage.removeItem("access_token"); fireEvent(window, new Event("storage")); });
  await screen.findByText("Sign in to read the conversation.");
  expect(screen.queryByText(MESSAGE.content)).toBeNull();
  expect(history.requests).toHaveLength(1);
});

it("discards an initial response that resolves after sign-out", async () => {
  const pending = pendingRead();
  stubInitialRead(() => pending.promise);
  localStorage.setItem("access_token", "synthetic-pending-history");
  render(<LocaleProvider initialLocale="en"><ChatPage /></LocaleProvider>);
  act(() => { localStorage.removeItem("access_token"); fireEvent(window, new Event("storage")); });
  await screen.findByText("Sign in to read the conversation.");
  await act(async () => pending.resolve(Response.json([MESSAGE])));
  expect(screen.queryByText(MESSAGE.content)).toBeNull();
});

it("clears loaded history when cursor access is denied", async () => {
  const history = stubAuthorizedHistory(HISTORY_PAGE);
  localStorage.setItem("access_token", history.policy.token);
  render(<LocaleProvider initialLocale="en"><ChatPage /></LocaleProvider>);
  await screen.findByText(HISTORY_PAGE[0].content);
  history.policy.token = "synthetic-revoked-access";
  fireEvent.scroll(screen.getByRole("main"));
  await screen.findByText("Sign in to read the conversation.");
  expect(screen.queryByText(HISTORY_PAGE[0].content)).toBeNull();
  expect(screen.queryByText(HISTORY_PAGE[49].content)).toBeNull();
});

it("refreshes unauthorized history through the real auth helper with the same AbortSignal", async () => {
  const history = stubAuthorizedHistory([MESSAGE], true);
  localStorage.setItem("access_token", "synthetic-expired-access");
  localStorage.setItem("refresh_token", "synthetic-history-refresh");
  render(<LocaleProvider initialLocale="en"><ChatPage /></LocaleProvider>);

  expect(await screen.findByText(MESSAGE.content)).toBeTruthy();
  expect(history.refreshRequests).toEqual([{ refresh_token: "synthetic-history-refresh" }]);
  expect(history.requests.map(request => request.authorization)).toEqual([
    "Bearer synthetic-expired-access", `Bearer ${history.policy.token}`,
  ]);
  expect(history.requests[0].signal).toBeInstanceOf(AbortSignal);
  expect(history.requests[1].signal).toBe(history.requests[0].signal);
  expect(history.requests[1].signal?.aborted).toBe(false);
  expect(history.unexpected).toEqual([]);
});
