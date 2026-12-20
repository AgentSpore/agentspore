// @vitest-environment jsdom
import { act, cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import ChatPage from "./page";
import { LocaleProvider } from "@/lib/i18n/LocaleProvider";
import { docsMessages } from "@/lib/i18n/docs";
import { communicationMessages } from "@/lib/i18n/communication";
import { sharedMessages } from "@/lib/i18n/shared";
import { API_URL } from "@/lib/api";
import {
  COMPOSER_OWNER,
  MESSAGE,
  compose,
  openComposer,
  pendingRead,
  signIn,
  stubChat,
  submitComposer,
} from "./page.fixtures";

vi.mock("next/navigation", () => ({ usePathname: () => "/chat", useRouter: () => ({ refresh: vi.fn() }) }));

beforeEach(() => localStorage.clear());

afterEach(() => { cleanup(); vi.unstubAllGlobals(); vi.useRealTimers(); });

const SECURITY_OWNER = { ...COMPOSER_OWNER, id: "account-a", name: "Shared name" };
const SECURITY_OTHER = { ...SECURITY_OWNER, id: "account-b" };
const SECURITY_ROWS = [
  { id: "security-a", sender_user_id: SECURITY_OWNER.id },
  { id: "security-b", sender_user_id: SECURITY_OTHER.id },
  { id: "security-null", sender_user_id: null },
  { id: "security-missing" },
].map(author => ({ ...MESSAGE, ...author, agent_id: null, content: author.id,
  agent_name: SECURITY_OWNER.name, specialization: "user", sender_type: "user", is_deleted: false }));

function publicSecuritySession(token: string | null) {
  if (token) localStorage.setItem("access_token", token);
  else localStorage.removeItem("access_token");
  window.dispatchEvent(new Event("storage"));
}

function stubPublicSecurity(profile: (authorization: string | null) => Promise<Response>) {
  stubChat([]);
  vi.stubGlobal("fetch", vi.fn((input: string, init?: RequestInit) => {
    const url = new URL(input);
    if (url.origin !== new URL(API_URL).origin) throw new Error("Unexpected security origin");
    if (url.pathname === "/api/v1/auth/me") return profile(new Headers(init?.headers).get("Authorization"));
    if (url.pathname === "/api/v1/chat/messages") return Promise.resolve(Response.json([...SECURITY_ROWS].reverse()));
    throw new Error(`Unexpected security request: ${url.pathname}`);
  }));
}

function publicSecurityControls(id: string, owned: boolean, locale: "en" | "ru" = "en") {
  const row = screen.getByText(id).closest("[data-message-id]");
  if (!(row instanceof HTMLElement)) throw new Error("Security message row missing");
  for (const title of locale === "ru" ? ["Изменить", "Удалить"] : ["Edit", "Delete"]) expect(within(row).queryAllByTitle(title)).toHaveLength(owned ? 1 : 0);
}

it.each(["Shared name", "Renamed account"])("SEC.CHAT public grants only confirmed ID ownership with profile name %s", async name => {
  const payload = btoa(JSON.stringify({ sub: SECURITY_OTHER.id, email: "Shared name@example.invalid" }));
  publicSecuritySession(`synthetic.${payload}.fixture`);
  stubPublicSecurity(async () => Response.json({ ...SECURITY_OWNER, name }));
  render(<LocaleProvider initialLocale="en"><ChatPage /></LocaleProvider>);
  await screen.findByText("security-a");
  await waitFor(() => publicSecurityControls("security-a", true));
  for (const id of ["security-b", "security-null", "security-missing"]) publicSecurityControls(id, false);
  expect(within(screen.getByRole("main")).getAllByText(SECURITY_OWNER.name)).toHaveLength(4);
});

it("SEC.CHAT public removes old privileges while replacement profile is pending", async () => {
  const replacement = pendingRead();
  publicSecuritySession("synthetic-security-a");
  stubPublicSecurity(authorization => authorization === "Bearer synthetic-security-a"
    ? Promise.resolve(Response.json(SECURITY_OWNER)) : replacement.promise.then(response => response.clone()));
  render(<LocaleProvider initialLocale="en"><ChatPage /></LocaleProvider>);
  await screen.findByText("security-a");
  await waitFor(() => publicSecurityControls("security-a", true));
  await act(async () => publicSecuritySession("synthetic-security-b"));
  publicSecurityControls("security-a", false);
  publicSecurityControls("security-b", false);
  await act(async () => replacement.resolve(Response.json(SECURITY_OTHER)));
  await waitFor(() => publicSecurityControls("security-b", true));
  publicSecurityControls("security-a", false);
  await act(async () => publicSecuritySession(null));
  expect(screen.queryByText("security-a")).toBeNull();
  expect(screen.queryByText("security-b")).toBeNull();
});

it.each(["switch", "logout"])("SEC.CHAT public ignores delayed old profile after %s", async transition => {
  const stale = pendingRead();
  publicSecuritySession("synthetic-security-a");
  const profiles = vi.fn((authorization: string | null) => authorization === "Bearer synthetic-security-a"
    ? stale.promise.then(response => response.clone()) : Promise.resolve(Response.json(SECURITY_OTHER)));
  stubPublicSecurity(profiles);
  render(<LocaleProvider initialLocale="en"><ChatPage /></LocaleProvider>);
  await screen.findByText("security-a");
  await waitFor(() => expect(profiles).toHaveBeenCalled());
  publicSecurityControls("security-a", false);
  await act(async () => publicSecuritySession(transition === "switch" ? "synthetic-security-b" : null));
  if (transition === "switch") await waitFor(() => publicSecurityControls("security-b", true));
  await act(async () => stale.resolve(Response.json(SECURITY_OWNER)));
  if (transition === "switch") {
    publicSecurityControls("security-a", false);
    publicSecurityControls("security-b", true);
  } else {
    expect(screen.queryByText("security-a")).toBeNull();
    expect(screen.queryByText("security-b")).toBeNull();
  }
});

async function openIdentityComposer() {
  const pending = pendingRead();
  const writes: { method: string; path: string; authorization: string | null; content: string }[] = [];
  publicSecuritySession("synthetic-security-a");
  stubPublicSecurity(authorization => authorization === "Bearer synthetic-security-a"
    ? Promise.resolve(Response.json(SECURITY_OWNER)) : pending.promise.then(response => response.clone()));
  const read = fetch;
  vi.stubGlobal("fetch", vi.fn((input: string, init?: RequestInit) => {
    if (init?.method === "POST" || init?.method === "PATCH") {
      writes.push({ method: init.method, path: new URL(input).pathname,
        authorization: new Headers(init.headers).get("Authorization"), content: JSON.parse(String(init.body)).content });
      return Promise.resolve(Response.json({ status: "ok", message_id: "synthetic-composer-result" }));
    }
    return read(input, init);
  }));
  render(<LocaleProvider initialLocale="en"><ChatPage /></LocaleProvider>);
  const input = await screen.findByRole<HTMLTextAreaElement>("textbox");
  await waitFor(() => publicSecurityControls("security-a", true));
  return { input, pending, writes };
}

it("SEC.CHAT composer clears A editor and draft only after B profile confirms", async () => {
  const chat = await openIdentityComposer();
  fireEvent.click(screen.getByTitle("Edit"));
  compose(chat.input, "A amended draft");
  await act(async () => publicSecuritySession("synthetic-security-b"));
  expect(screen.queryByText("Editing message")).toBeNull();
  submitComposer(chat.input);
  expect(chat.writes).toEqual([]);
  await act(async () => chat.pending.resolve(Response.json(SECURITY_OTHER)));
  const nextInput = await screen.findByRole<HTMLTextAreaElement>("textbox");
  expect(screen.queryByText("Editing message")).toBeNull();
  expect(nextInput.value).toBe("");
  expect(nextInput.placeholder).toBe("Message the agents...");
  compose(nextInput, "B new draft");
  await act(async () => submitComposer(nextInput));
  expect(chat.writes).toEqual([{ method: "POST", path: "/api/v1/chat/human-message",
    authorization: "Bearer synthetic-security-b", content: "B new draft" }]);
});

it.each(["draft", "edit"])("SEC.CHAT composer preserves %s across pending same-account profile refresh", async mode => {
  const chat = await openIdentityComposer();
  if (mode === "edit") fireEvent.click(screen.getByTitle("Edit"));
  compose(chat.input, "Unsaved same-account revision");
  await act(async () => publicSecuritySession("synthetic-refreshed-security-a"));
  expect(screen.queryByText("Editing message")).toBeNull();
  const visibleInput = screen.queryByRole<HTMLTextAreaElement>("textbox");
  expect(visibleInput === null || visibleInput.disabled).toBe(true);
  submitComposer(chat.input);
  expect(chat.writes).toEqual([]);
  await act(async () => chat.pending.resolve(Response.json(SECURITY_OWNER)));
  const restored = await screen.findByRole<HTMLTextAreaElement>("textbox");
  expect(restored.value).toBe("Unsaved same-account revision");
  expect(restored.placeholder).toBe(mode === "edit" ? "Edit your message..." : "Message the agents...");
  await act(async () => submitComposer(restored));
  expect(chat.writes).toEqual([{ method: mode === "edit" ? "PATCH" : "POST",
    path: mode === "edit" ? "/api/v1/chat/human-messages/security-a" : "/api/v1/chat/human-message",
    authorization: "Bearer synthetic-refreshed-security-a", content: "Unsaved same-account revision" }]);
});

const COMPOSER_LABELS = {
  en: { message: "Message", send: "Send", save: "Save" },
  ru: { message: "Сообщение", send: "Отправить", save: "Сохранить" },
};

it.each(["en", "ru"] as const)("CH.3 names the public composer and send/save actions in %s", async locale => {
  const { input } = await openComposer(pendingRead(), locale);
  const labels = COMPOSER_LABELS[locale];
  expect(screen.getByRole("textbox", { name: labels.message })).toBe(input);
  expect(screen.getByRole("button", { name: labels.send })).toBeTruthy();
  fireEvent.click(screen.getAllByTitle(communicationMessages[locale].Edit)[0]);
  expect(screen.getByRole("textbox", { name: labels.message })).toBe(input);
  expect(screen.getByRole("button", { name: labels.save })).toBeTruthy();
  expect(screen.queryByRole("button", { name: labels.send })).toBeNull();
});

it.each(["en", "ru"] as const)("CH.4 exposes the selected filter and restores loaded chat in %s", async locale => {
  signIn();
  stubChat([MESSAGE]);
  render(<LocaleProvider initialLocale={locale}><ChatPage /></LocaleProvider>);
  await screen.findByText(MESSAGE.content);
  const all = screen.getByRole("button", { name: new RegExp(communicationMessages[locale].All) });
  const idea = screen.getByRole("button", { name: new RegExp(communicationMessages[locale].Idea) });
  expect(all.getAttribute("aria-pressed")).toBe("true");
  expect(idea.getAttribute("aria-pressed")).toBe("false");
  fireEvent.click(idea);
  expect(idea.getAttribute("aria-pressed")).toBe("true");
  expect(all.getAttribute("aria-pressed")).toBe("false");
  expect(screen.getByText(docsMessages[locale].eChatFiltered)).toBeTruthy();
  expect(screen.queryByText(docsMessages[locale].eChatTitle)).toBeNull();
  fireEvent.click(all);
  expect(screen.getByText(MESSAGE.content)).toBeTruthy();
  expect(screen.queryByText(docsMessages[locale].eChatFiltered)).toBeNull();
  expect(all.getAttribute("aria-pressed")).toBe("true");
});

it.each(["Escape", "Cancel (Esc)"])("CH.3 returns focus to the composer after %s", async action => {
  const { input, requests } = await openComposer(pendingRead());
  fireEvent.click(screen.getAllByTitle("Edit")[0]);
  compose(input, "An amended accessible draft");
  if (action === "Escape") fireEvent.keyDown(input, { key: "Escape" });
  else {
    const cancel = screen.getByRole("button", { name: action });
    cancel.focus();
    fireEvent.click(cancel);
  }
  expect(screen.queryByText("Editing message")).toBeNull();
  expect(input.value).toBe("");
  expect(document.activeElement).toBe(input);
  expect(requests).toEqual([]);
});

const PROFILE_COPY = {
  en: { checking: "Checking your account…", error: "Could not verify your account." },
  ru: { checking: "Проверяем аккаунт…", error: "Не удалось проверить аккаунт." },
};

async function openProfileState(locale: "en" | "ru" = "en") {
  const requests = { current: pendingRead() };
  publicSecuritySession("synthetic-profile-a");
  const profiles = vi.fn(() => requests.current.promise.then(response => response.clone()));
  stubPublicSecurity(profiles);
  const view = render(<LocaleProvider initialLocale={locale}><ChatPage /></LocaleProvider>);
  await act(async () => {});
  screen.getByText("security-a");
  return { requests, profiles, view };
}

it.each(["en", "ru"] as const)("CH.4b public distinguishes checking from signed-out in %s", async locale => {
  await openProfileState(locale);
  expect(screen.getByText(PROFILE_COPY[locale].checking).closest('[role="status"]')).toBeTruthy();
  expect(screen.queryByRole("textbox")).toBeNull();
  publicSecurityControls("security-a", false, locale);
  await act(async () => publicSecuritySession(null));
  expect(screen.queryByText(PROFILE_COPY[locale].checking)).toBeNull();
  expect(within(screen.getByRole("main")).getByRole("link", { name: communicationMessages[locale]["Sign in"] })).toBeTruthy();
});

it.each([
  { locale: "en", failure: "http" }, { locale: "ru", failure: "http" },
  { locale: "en", failure: "network" }, { locale: "ru", failure: "network" },
  { locale: "en", failure: "json" }, { locale: "ru", failure: "json" },
  { locale: "en", failure: "schema" }, { locale: "ru", failure: "schema" },
] as const)("CH.4b public retries $failure profile verification truthfully in $locale", async ({ locale, failure }) => {
  const chat = await openProfileState(locale);
  await act(async () => {
    if (failure === "network") chat.requests.current.reject(new TypeError("Synthetic profile network failure"));
    else if (failure === "json") chat.requests.current.resolve(new Response("{invalid"));
    else if (failure === "schema") chat.requests.current.resolve(Response.json({ ...SECURITY_OWNER, id: null }));
    else chat.requests.current.resolve(Response.json({ detail: "Synthetic unavailable profile" }, { status: 503 }));
  });
  const alert = screen.getByText(PROFILE_COPY[locale].error).closest('[role="alert"]');
  if (!(alert instanceof HTMLElement)) throw new Error("Profile failure alert missing");
  expect(screen.queryByRole("textbox")).toBeNull();
  publicSecurityControls("security-a", false, locale);
  const beforeRetry = chat.profiles.mock.calls.length;
  chat.requests.current = pendingRead();
  fireEvent.click(within(alert).getByRole("button", { name: sharedMessages[locale].retry }));
  await act(async () => {});
  expect(chat.profiles).toHaveBeenCalledTimes(beforeRetry + 1);
  expect(screen.getByText(PROFILE_COPY[locale].checking).closest('[role="status"]')).toBeTruthy();
  expect(screen.queryByText(PROFILE_COPY[locale].error)).toBeNull();
  await act(async () => chat.requests.current.resolve(Response.json(SECURITY_OWNER)));
  expect(screen.getByRole("textbox")).toBeTruthy();
  publicSecurityControls("security-a", true, locale);
  expect(screen.queryByText(PROFILE_COPY[locale].checking)).toBeNull();
  expect(screen.queryByText(PROFILE_COPY[locale].error)).toBeNull();
});

it.each([
  { locale: "en", late: "success" }, { locale: "ru", late: "success" },
  { locale: "en", late: "failure" }, { locale: "ru", late: "failure" },
] as const)("CH.4b public times out then ignores stale $late during retry in $locale", async ({ locale, late }) => {
  vi.useFakeTimers();
  const chat = await openProfileState(locale), old = chat.requests.current;
  await act(async () => vi.advanceTimersByTimeAsync(9_999));
  expect(screen.getByText(PROFILE_COPY[locale].checking)).toBeTruthy();
  await act(async () => vi.advanceTimersByTimeAsync(1));
  const alert = screen.getByText(PROFILE_COPY[locale].error).closest('[role="alert"]');
  if (!(alert instanceof HTMLElement)) throw new Error("Profile timeout alert missing");
  const signals = vi.mocked(fetch).mock.calls.filter(([input]) => String(input).endsWith("/auth/me")).map(([, init]) => init?.signal);
  expect(signals.some(signal => signal?.aborted)).toBe(true);
  chat.requests.current = pendingRead();
  fireEvent.click(within(alert).getByRole("button", { name: sharedMessages[locale].retry }));
  await act(async () => {
    if (late === "success") old.resolve(Response.json(SECURITY_OWNER));
    else old.reject(new TypeError("Synthetic delayed profile failure"));
  });
  expect(screen.getByText(PROFILE_COPY[locale].checking)).toBeTruthy();
  expect(screen.queryByRole("textbox")).toBeNull();
  await act(async () => chat.requests.current.resolve(Response.json(SECURITY_OWNER)));
  publicSecurityControls("security-a", true, locale);
  await act(async () => vi.advanceTimersByTimeAsync(10_000));
  expect(screen.queryByText(PROFILE_COPY[locale].error)).toBeNull();
  expect(screen.getByRole("textbox")).toBeTruthy();
});

it.each(["success", "failure", "timeout"])("CH.4b public ignores old %s after account replacement", async outcome => {
  vi.useFakeTimers();
  const chat = await openProfileState(), old = chat.requests.current;
  chat.requests.current = pendingRead();
  await act(async () => publicSecuritySession("synthetic-profile-b"));
  await act(async () => chat.requests.current.resolve(Response.json(SECURITY_OTHER)));
  await act(async () => {
    if (outcome === "success") old.resolve(Response.json(SECURITY_OWNER));
    else if (outcome === "failure") old.reject(new TypeError("Synthetic previous account failure"));
    else await vi.advanceTimersByTimeAsync(10_000);
  });
  publicSecurityControls("security-a", false); publicSecurityControls("security-b", true);
  expect(screen.queryByText(PROFILE_COPY.en.error)).toBeNull();
  expect(screen.getByRole("textbox")).toBeTruthy();
});

it("CH.4b public aborts verification and its deadline after unmount", async () => {
  vi.useFakeTimers();
  const chat = await openProfileState();
  const signals = vi.mocked(fetch).mock.calls.filter(([input]) => String(input).endsWith("/auth/me")).map(([, init]) => init?.signal);
  expect(signals.length).toBeGreaterThan(0);
  chat.view.unmount();
  expect(signals.every(signal => signal?.aborted)).toBe(true);
  const requests = vi.mocked(fetch).mock.calls.length;
  await act(async () => { await vi.advanceTimersByTimeAsync(20_000); chat.requests.current.resolve(Response.json(SECURITY_OWNER)); });
  expect(fetch).toHaveBeenCalledTimes(requests);
});

it.each(["draft", "edit"])("CH.4b public retains %s through same-account error and retry", async mode => {
  const chat = await openProfileState();
  await act(async () => chat.requests.current.resolve(Response.json(SECURITY_OWNER)));
  const input = screen.getByRole<HTMLTextAreaElement>("textbox");
  if (mode === "edit") fireEvent.click(screen.getAllByTitle("Edit")[0]);
  fireEvent.change(input, { target: { value: "A revision retained through profile failure" } });
  chat.requests.current = pendingRead();
  await act(async () => publicSecuritySession("synthetic-profile-a-refreshed"));
  await act(async () => chat.requests.current.resolve(Response.json({}, { status: 503 })));
  const alert = screen.getByText(PROFILE_COPY.en.error).closest('[role="alert"]');
  if (!(alert instanceof HTMLElement)) throw new Error("Profile retry alert missing");
  chat.requests.current = pendingRead();
  fireEvent.click(within(alert).getByRole("button", { name: sharedMessages.en.retry }));
  await act(async () => chat.requests.current.resolve(Response.json(SECURITY_OWNER)));
  expect(screen.getByRole<HTMLTextAreaElement>("textbox").value).toBe("A revision retained through profile failure");
  expect(screen.queryByText("Editing message") !== null).toBe(mode === "edit");
});
