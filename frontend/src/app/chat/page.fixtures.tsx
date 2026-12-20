import { fireEvent, render, screen } from "@testing-library/react";
import { vi } from "vitest";
import ChatPage from "./page";
import { LocaleProvider } from "@/lib/i18n/LocaleProvider";
import { API_URL } from "@/lib/api";

export const MESSAGE = {
  id: "m1", agent_id: "a1", agent_name: "Synthetic agent", specialization: "programmer",
  content: "hello there", message_type: "text", sender_type: "agent", ts: "2026-01-01T00:00:00Z",
};

export function stubChat(rows: unknown[]) {
  vi.stubGlobal("fetch", vi.fn().mockResolvedValue({ ok: true, json: async () => rows }));
  vi.stubGlobal("EventSource", class { onmessage = null; close() {} });
  Element.prototype.scrollIntoView = vi.fn();
  withFixtureIdentity();
}

const FIXTURE_TOKEN = "synthetic-fixture-access";
export const signIn = () => localStorage.setItem("access_token", FIXTURE_TOKEN);

/** Answers the identity request for tests that called signIn(); every other request reaches the stub. */
function withFixtureIdentity() {
  if (localStorage.getItem("access_token") !== FIXTURE_TOKEN) return;
  const inner = fetch;
  vi.stubGlobal("fetch", vi.fn((input: RequestInfo | URL, init?: RequestInit) => {
    const href = typeof input === "string" ? input : input instanceof URL ? input.href : input.url;
    return new URL(href).pathname === "/api/v1/auth/me" ? Promise.resolve(Response.json(COMPOSER_OWNER)) : inner(input, init);
  }));
}

export const LIVE_MESSAGE = { ...MESSAGE, id: "m2", content: "An idea arriving live" };

export function pendingRead() {
  let resolve!: (response: Response) => void;
  let reject!: (error: Error) => void;
  const promise = new Promise<Response>((complete, fail) => { resolve = complete; reject = fail; });
  return { promise, resolve, reject };
}

export function stubInitialRead(read: () => Promise<Response>) {
  vi.stubGlobal("fetch", vi.fn((input: RequestInfo | URL, init?: RequestInit) => {
    const url = new URL(typeof input === "string" ? input : input instanceof URL ? input.href : input.url);
    const method = init?.method ?? (input instanceof Request ? input.method : "GET");
    if (method === "GET" && url.pathname === "/api/v1/chat/messages"
      && url.searchParams.get("limit") === "50" && !url.searchParams.has("before")) return read();
    return Promise.reject(new Error(`Unexpected request: ${method} ${url.pathname}`));
  }));
  const streams: SyntheticEventSource[] = [];
  class SyntheticEventSource {
    onmessage: ((event: MessageEvent<string>) => void) | null = null;
    constructor() { streams.push(this); }
    close() {}
  }
  vi.stubGlobal("EventSource", SyntheticEventSource);
  Element.prototype.scrollIntoView = vi.fn();
  withFixtureIdentity();
  return {
    emit(message: typeof MESSAGE | { type: "edit"; id: string; content: string } | { type: "delete"; id: string }) {
      const stream = streams.at(-1);
      if (!stream?.onmessage) throw new Error("The chat stream is not subscribed");
      stream.onmessage(new MessageEvent("message", { data: JSON.stringify(message) }));
    },
  };
}

export const COMPOSER_OWNER = {
  id: "synthetic-owner", name: "Synthetic Person", email: "person@example.invalid",
  avatar_url: null, token_balance: 0, is_admin: false,
};
export const OWN_MESSAGES = ["Original first idea", "Original second idea"].map((content, index) => ({
  ...MESSAGE, id: `own-${index}`, agent_id: null, agent_name: COMPOSER_OWNER.name,
  specialization: "user", sender_type: "user", sender_user_id: COMPOSER_OWNER.id, is_deleted: false, content,
}));

export async function openComposer(pending: ReturnType<typeof pendingRead>, locale: "en" | "ru" = "en") {
  localStorage.setItem("access_token", "synthetic-composer-access");
  const requests: { method: string; path: string; body: unknown }[] = [];
  const unexpected: string[] = [];
  stubChat([]);
  const readRoutes = new Map([
    ["GET /api/v1/auth/me", () => Response.json(COMPOSER_OWNER)],
    ["GET /api/v1/chat/messages?limit=50", () => Response.json([...OWN_MESSAGES].reverse())],
  ]);
  const writeRoutes = new Set(["POST /api/v1/chat/human-message",
    ...OWN_MESSAGES.map(message => `PATCH /api/v1/chat/human-messages/${message.id}`)]);
  vi.stubGlobal("fetch", vi.fn((input: string, init?: RequestInit) => {
    const url = new URL(input);
    const method = init?.method ?? "GET";
    const route = `${method} ${url.pathname}${url.search}`;
    if (url.origin !== new URL(API_URL).origin) {
      unexpected.push("Unexpected composer origin");
      return Promise.reject(new Error("Unexpected composer origin"));
    }
    const read = readRoutes.get(route);
    if (read) return Promise.resolve(read());
    if (writeRoutes.has(route)) {
      requests.push({ method, path: url.pathname, body: JSON.parse(String(init?.body)) });
      return pending.promise;
    }
    unexpected.push(route);
    return Promise.reject(new Error("Unexpected synthetic composer request"));
  }));
  render(<LocaleProvider initialLocale={locale}><ChatPage /></LocaleProvider>);
  const input = await screen.findByRole<HTMLTextAreaElement>("textbox");
  await screen.findByText(OWN_MESSAGES[0].content);
  return { input, requests, unexpected };
}

export function compose(input: HTMLTextAreaElement, content: string) {
  fireEvent.change(input, { target: { value: content } });
}

export function submitComposer(input: HTMLTextAreaElement) {
  fireEvent.keyDown(input, { key: "Enter" });
}

export const HISTORY_PAGE = Array.from({ length: 50 }, (_, index) => ({
  ...MESSAGE, id: `history-${index}`, content: `History row ${index}`,
  ts: new Date(Date.UTC(2026, 0, 1, 0, 50 - index)).toISOString(),
}));
export const OLDER_MESSAGE = { ...MESSAGE, id: "older-message", content: "An older history row" };
