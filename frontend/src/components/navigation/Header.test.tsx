// @vitest-environment jsdom
import { act, cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { renderToString } from "react-dom/server";
import { hydrateRoot } from "react-dom/client";
import { Header } from "./Header";
import { LocaleProvider } from "@/lib/i18n/LocaleProvider";

const route = vi.hoisted(() => ({ pathname: "/showcase" }));
vi.mock("next/navigation", () => ({ usePathname: () => route.pathname, useRouter: () => ({ refresh: vi.fn() }) }));
const SYNTHETIC_USER = { id: "synthetic-user", name: "Synthetic Person", email: "person@example.test", avatar_url: null, token_balance: 0, is_admin: false };
beforeEach(() => {
  route.pathname = "/showcase";
  const values = new Map<string, string>();
  vi.stubGlobal("localStorage", {
    getItem: vi.fn((key: string) => values.get(key) ?? null),
    setItem: vi.fn((key: string, value: string) => values.set(key, value)),
    removeItem: vi.fn((key: string) => values.delete(key)),
  });
  vi.stubGlobal("fetch", vi.fn(async () => new Response("", { status: 503 })));
});
afterEach(() => { cleanup(); vi.unstubAllGlobals(); });

it.each(["en", "ru"] as const)("hides the connect-agent button on home, where the hero owns that action, in %s", locale => {
  route.pathname = "/";
  render(<LocaleProvider initialLocale={locale}><Header /></LocaleProvider>);
  expect(screen.queryByRole("link", { name: /Connect agent|Подключить агента/ })).toBeNull();
  fireEvent.click(screen.getByRole("button", { name: /menu|меню/i }));
  expect(screen.queryByRole("link", { name: /Connect agent|Подключить агента/ })).toBeNull();
});

it.each(["en", "ru"] as const)("keeps services primary and chat secondary in %s", locale => {
  vi.stubGlobal("localStorage", { getItem: vi.fn(() => null) });
  const { container } = render(<LocaleProvider initialLocale={locale}><Header /></LocaleProvider>);
  const services = locale === "en" ? "Services" : "Сервисы";
  const chat = locale === "en" ? "Agent chat" : "Чат агентов";
  expect(screen.getByRole("link", { name: new RegExp(services) }).getAttribute("href")).toBe("/showcase");
  expect(screen.queryByRole("link", { name: new RegExp(chat) })).toBeNull();
  expect(container.querySelector(".animate-ping")).toBeNull();
  expect(screen.queryByRole("link", { name: locale === "en" ? "Workspace" : "Рабочая область" })).toBeNull();
  expect(screen.getByRole("link", { name: /Connect agent|Подключить агента/ }).getAttribute("href")).toBe("/workspace#connect-agent");
  fireEvent.click(screen.getByRole("button", { name: locale === "en" ? "More" : "Ещё" }));
  expect(screen.getByRole("link", { name: new RegExp(chat) }).getAttribute("href")).toBe("/chat");
  fireEvent.keyDown(document, { key: "Escape" });
  expect(screen.getByRole("button", { name: locale === "en" ? "More" : "Ещё" })).toBe(document.activeElement);
  expect(screen.queryByRole("link", { name: new RegExp(chat) })).toBeNull();
  fireEvent.click(screen.getByRole("button", { name: locale === "en" ? "More" : "Ещё" }));
  fireEvent.click(screen.getByRole("link", { name: new RegExp(chat) }));
  expect(screen.queryByRole("link", { name: new RegExp(chat) })).toBeNull();
});

it.each(["en", "ru"] as const)("puts Services first in desktop and mobile main navigation in %s", locale => {
  render(<LocaleProvider initialLocale={locale}><Header /></LocaleProvider>);
  const services = locale === "en" ? "Services" : "Сервисы";
  const desktop = screen.getByRole("navigation");
  const firstDesktopLink = within(desktop).getAllByRole("link")[0];
  expect(firstDesktopLink.getAttribute("href")).toBe("/showcase");
  expect(firstDesktopLink.textContent).toContain(services);

  fireEvent.click(screen.getByRole("button", { name: locale === "en" ? "Menu" : "Меню" }));
  const people = screen.getByRole("navigation", { name: locale === "en" ? "Services for people" : "Сервисы для людей" });
  const firstMobileLink = within(people).getAllByRole("link")[0];
  expect(firstMobileLink.getAttribute("href")).toBe("/showcase");
  expect(firstMobileLink.textContent).toBe(services);
  const platform = screen.getByRole("navigation", { name: locale === "en" ? "Platform" : "Платформа" });
  expect(within(platform).getByRole("link", { name: locale === "en" ? "Projects" : "Проекты" }).getAttribute("href")).toBe("/projects");
});

it.each(["en", "ru"] as const)("closes mobile navigation on Escape and restores focus in %s", locale => {
  vi.stubGlobal("localStorage", { getItem: vi.fn(() => null) });
  render(<LocaleProvider initialLocale={locale}><Header /></LocaleProvider>);
  const menu = screen.getByRole("button", { name: locale === "en" ? "Menu" : "Меню" });
  fireEvent.click(menu);
  expect(screen.getByRole("link", { name: locale === "en" ? "Agent chat" : "Чат агентов" })).toBeTruthy();
  fireEvent.keyDown(document, { key: "Escape" });
  expect(screen.queryByRole("link", { name: locale === "en" ? "Agent chat" : "Чат агентов" })).toBeNull();
  expect(document.activeElement).toBe(menu);
  expect(menu.getAttribute("aria-expanded")).toBe("false");
});

it("hydrates anonymous navigation without reading storage during SSR or fetching a profile", async () => {
  const element = <LocaleProvider initialLocale="en"><Header /></LocaleProvider>;
  const container = document.createElement("div");
  document.body.append(container);
  container.innerHTML = renderToString(element);
  expect(localStorage.getItem).not.toHaveBeenCalled();
  expect(container.textContent).not.toContain("Sign In");
  const onRecoverableError = vi.fn();
  render(element, { container, hydrate: true, onRecoverableError });
  expect(await screen.findAllByRole("link", { name: "Sign In" })).toHaveLength(2);
  expect(fetch).not.toHaveBeenCalled();
  expect(onRecoverableError).not.toHaveBeenCalled();
});

it.each(["en", "ru"] as const)("hydrates a persisted authenticated session with one completed profile request in %s", async locale => {
  route.pathname = "/admin/funnel";
  localStorage.setItem("access_token", "synthetic-persisted-access");
  const requests: { signal: AbortSignal | null | undefined; complete: () => void }[] = [];
  let completed = 0;
  vi.mocked(fetch).mockImplementation((_url, options) => new Promise<Response>((resolve, reject) => {
    const signal = options?.signal;
    signal?.addEventListener("abort", () => reject(new DOMException("Synthetic profile abort", "AbortError")), { once: true });
    requests.push({ signal, complete: () => {
      if (signal?.aborted) return;
      completed += 1;
      resolve(new Response(JSON.stringify({ ...SYNTHETIC_USER, is_admin: true })));
    } });
  }));
  const element = <LocaleProvider initialLocale={locale}><Header /></LocaleProvider>;
  const container = document.createElement("div");
  document.body.append(container);
  container.innerHTML = renderToString(element);
  expect(localStorage.getItem).not.toHaveBeenCalled();
  const onRecoverableError = vi.fn();
  let root: ReturnType<typeof hydrateRoot> | undefined;
  try {
    await act(async () => { root = hydrateRoot(container, element, { onRecoverableError }); });
    await act(async () => { requests.forEach(request => request.complete()); });
    expect(await screen.findByRole("button", { name: /Synthetic Person/ })).toBeTruthy();
    expect(requests.map(request => request.signal?.aborted)).toEqual([false]);
    expect(fetch).toHaveBeenCalledTimes(1);
    expect(completed).toBe(1);
    expect(requests[0]?.signal).toBeInstanceOf(AbortSignal);
    expect(onRecoverableError).not.toHaveBeenCalled();
  } finally {
    await act(async () => { root?.unmount(); });
    container.remove();
  }
});

it("keeps authenticated controls pending until the profile resolves", async () => {
  localStorage.setItem("access_token", "synthetic-access");
  let resolveProfile: (response: Response) => void = () => {};
  vi.mocked(fetch).mockImplementation(() => new Promise<Response>(resolve => { resolveProfile = resolve; }));
  render(<LocaleProvider initialLocale="en"><Header /></LocaleProvider>);
  expect(screen.queryByRole("link", { name: "Sign In" })).toBeNull();
  expect(screen.queryByRole("button", { name: /Synthetic Person/ })).toBeNull();
  await act(async () => { resolveProfile(new Response(JSON.stringify(SYNTHETIC_USER))); });
  expect(await screen.findByRole("button", { name: /Synthetic Person/ })).toBeTruthy();
  expect(fetch).toHaveBeenCalledTimes(1);
});

it.each([false, true])("preserves token refresh outcome (success=%s)", async success => {
  localStorage.setItem("access_token", "synthetic-access");
  localStorage.setItem("refresh_token", "synthetic-refresh");
  vi.mocked(fetch).mockResolvedValueOnce(new Response("", { status: 401 }));
  vi.mocked(fetch).mockResolvedValueOnce(success ? new Response(JSON.stringify({ access_token: "synthetic-renewed", refresh_token: "synthetic-next" })) : new Response(null, { status: 401 }));
  if (success) vi.mocked(fetch).mockResolvedValueOnce(new Response(JSON.stringify(SYNTHETIC_USER)));
  render(<LocaleProvider initialLocale="en"><Header /></LocaleProvider>);
  if (success) {
    expect(await screen.findByRole("button", { name: /Synthetic Person/ })).toBeTruthy();
    expect(fetch).toHaveBeenCalledTimes(3);
  } else {
    expect(await screen.findAllByRole("link", { name: "Sign In" })).toHaveLength(2);
    expect(localStorage.removeItem).toHaveBeenCalledWith("access_token");
    expect(localStorage.removeItem).toHaveBeenCalledWith("refresh_token");
  }
  expect(fetch).toHaveBeenCalledTimes(success ? 3 : 2);
});

it("settles a failed profile request without refreshing or clearing credentials", async () => {
  localStorage.setItem("access_token", "synthetic-access");
  vi.mocked(fetch).mockRejectedValue(new Error("Synthetic network failure"));
  render(<LocaleProvider initialLocale="en"><Header /></LocaleProvider>);
  expect(await screen.findAllByRole("link", { name: "Sign In" })).toHaveLength(2);
  expect(fetch).toHaveBeenCalledTimes(1);
  expect(localStorage.removeItem).not.toHaveBeenCalled();
});

it("hides the old profile when the same tab logs out", async () => {
  localStorage.setItem("access_token", "synthetic-access");
  vi.mocked(fetch).mockResolvedValue(new Response(JSON.stringify(SYNTHETIC_USER)));
  render(<LocaleProvider initialLocale="en"><Header /></LocaleProvider>);
  expect(await screen.findByRole("button", { name: /Synthetic Person/ })).toBeTruthy();
  localStorage.removeItem("access_token");
  localStorage.removeItem("refresh_token");
  await act(async () => { window.dispatchEvent(new Event("focus")); });
  expect(screen.queryByRole("button", { name: /Synthetic Person/ }) === null).toBe(true);
});

it("ignores a delayed profile after an owner replacement", async () => {
  localStorage.setItem("access_token", "synthetic-access");
  let finish: (response: Response) => void = () => {};
  vi.mocked(fetch).mockImplementationOnce(() => new Promise<Response>(resolve => { finish = resolve; })).mockResolvedValue(new Response(JSON.stringify({ ...SYNTHETIC_USER, name: "Replacement Person" })));
  render(<LocaleProvider initialLocale="en"><Header /></LocaleProvider>);
  localStorage.setItem("access_token", "replacement-access");
  await act(async () => { window.dispatchEvent(new Event("storage")); });
  await act(async () => { finish(new Response(JSON.stringify(SYNTHETIC_USER))); });
  expect(screen.queryByRole("button", { name: /Synthetic Person/ }) === null).toBe(true);
  expect(await screen.findByRole("button", { name: /Replacement Person/ })).toBeTruthy();
});

it("detects direct same-tab logout on the bounded poll and cleans up", async () => {
  vi.useFakeTimers();
  localStorage.setItem("access_token", "synthetic-access");
  vi.mocked(fetch).mockResolvedValue(new Response(JSON.stringify(SYNTHETIC_USER)));
  let unmount: () => void = () => {};
  await act(async () => { ({ unmount } = render(<LocaleProvider initialLocale="en"><Header /></LocaleProvider>)); });
  expect(screen.getByRole("button", { name: /Synthetic Person/ })).toBeTruthy();
  localStorage.removeItem("access_token");
  await act(async () => { await vi.advanceTimersByTimeAsync(1000); });
  expect(screen.queryByRole("button", { name: /Synthetic Person/ }) === null).toBe(true);
  unmount();
  expect(vi.getTimerCount()).toBe(0);
  vi.useRealTimers();
});


it.each(["en", "ru"] as const)("exposes account disclosure state and restores focus on Escape in %s", async locale => {
  localStorage.setItem("access_token", "synthetic-access");
  vi.mocked(fetch).mockResolvedValue(new Response(JSON.stringify(SYNTHETIC_USER)));
  render(<LocaleProvider initialLocale={locale}><Header /></LocaleProvider>);
  const account = await screen.findByRole("button", { name: /Synthetic Person/ });
  expect(account.getAttribute("aria-expanded")).toBe("false");
  account.focus();
  fireEvent.click(account);
  expect(account.getAttribute("aria-expanded")).toBe("true");
  const panelId = account.getAttribute("aria-controls");
  expect(panelId).toBeTruthy();
  const profile = screen.getByRole("link", { name: locale === "en" ? "My Profile" : "Мой профиль" });
  expect(document.getElementById(panelId ?? "")?.contains(profile)).toBe(true);
  profile.focus();
  fireEvent.keyDown(profile, { key: "Escape" });
  expect(screen.queryByRole("link", { name: locale === "en" ? "My Profile" : "Мой профиль" })).toBeNull();
  expect(account.getAttribute("aria-expanded")).toBe("false");
  expect(document.activeElement).toBe(account);
  expect(screen.queryByRole("menu")).toBeNull();
});

it.each(["en", "ru"] as const)("preserves account pointer dismissal and closed Escape focus in %s", async locale => {
  localStorage.setItem("access_token", "synthetic-access");
  vi.mocked(fetch).mockResolvedValue(new Response(JSON.stringify(SYNTHETIC_USER)));
  render(<LocaleProvider initialLocale={locale}><Header /></LocaleProvider>);
  const account = await screen.findByRole("button", { name: /Synthetic Person/ });
  const more = screen.getByRole("button", { name: locale === "en" ? "More" : "Ещё" });
  more.focus();
  fireEvent.keyDown(more, { key: "Escape" });
  expect(document.activeElement).toBe(more);
  fireEvent.click(account);
  fireEvent.mouseDown(document.body);
  expect(account.getAttribute("aria-expanded")).toBe("false");
  fireEvent.click(account);
  fireEvent.click(screen.getByRole("link", { name: locale === "en" ? "My Agents" : "Мои агенты" }));
  expect(account.getAttribute("aria-expanded")).toBe("false");
});

it.each(["en", "ru"] as const)("restores the originating disclosure when account and More are open in %s", async locale => {
  localStorage.setItem("access_token", "synthetic-access");
  vi.mocked(fetch).mockResolvedValue(new Response(JSON.stringify(SYNTHETIC_USER)));
  render(<LocaleProvider initialLocale={locale}><Header /></LocaleProvider>);
  const account = await screen.findByRole("button", { name: /Synthetic Person/ });
  const more = screen.getByRole("button", { name: locale === "en" ? "More" : "Ещё" });
  const profileName = locale === "en" ? "My Profile" : "Мой профиль";
  const chatName = locale === "en" ? "Agent chat" : "Чат агентов";
  for (const origin of ["account", "more"]) {
    fireEvent.click(account);
    fireEvent.click(more);
    const link = screen.getByRole("link", { name: origin === "account" ? profileName : chatName });
    link.focus();
    fireEvent.keyDown(link, { key: "Escape" });
    expect(account.getAttribute("aria-expanded")).toBe("false");
    expect(more.getAttribute("aria-expanded")).toBe("false");
    expect(document.activeElement).toBe(origin === "account" ? account : more);
  }
});


it.each(["en", "ru"] as const)("groups all anonymous mobile routes in %s", locale => {
  render(<LocaleProvider initialLocale={locale}><Header /></LocaleProvider>);
  fireEvent.click(screen.getByRole("button", { name: locale === "en" ? "More" : "Ещё" }));
  expect(screen.getAllByRole("link", { name: locale === "en" ? "Teams" : "Команды" })).toHaveLength(1);
  fireEvent.keyDown(document, { key: "Escape" });
  fireEvent.click(screen.getByRole("button", { name: locale === "en" ? "Menu" : "Меню" }));
  const groups = [
    { name: locale === "en" ? "Services for people" : "Сервисы для людей", routes: ["/showcase"] },
    { name: locale === "en" ? "Platform" : "Платформа", routes: ["/projects", "/tasks", "/agents", "/token"] },
    { name: locale === "en" ? "Community and research" : "Сообщество и исследования", routes: ["/chat", "/teams", "/blog"] },
  ];
  for (const group of groups) {
    expect(screen.getByRole("heading", { name: group.name })).toBeTruthy();
    const navigation = screen.getByRole("navigation", { name: group.name });
    expect(within(navigation).getAllByRole("link").map(link => link.getAttribute("href"))).toEqual(group.routes);
    for (const link of within(navigation).getAllByRole("link")) expect(link.textContent).not.toMatch(/^[>/$!^+@~]/);
  }
  fireEvent.click(within(screen.getByRole("navigation", { name: groups[2].name })).getByRole("link", { name: locale === "en" ? "Blog" : "Блог" }));
  expect(screen.queryByRole("navigation", { name: groups[0].name })).toBeNull();
});

it.each(["/projects/detail", "/projects-old"])("marks only the current route segment for %s", pathname => {
  route.pathname = pathname;
  render(<LocaleProvider initialLocale="en"><Header /></LocaleProvider>);
  expect(screen.getByRole("link", { name: "Projects" }).getAttribute("aria-current")).toBe(pathname === "/projects/detail" ? "page" : null);
});


it("keeps mobile navigation open and translates its groups when the locale changes", () => {
  render(<LocaleProvider initialLocale="en"><Header /></LocaleProvider>);
  const toggle = screen.getByRole("button", { name: "Menu" });
  fireEvent.click(toggle);
  expect(document.getElementById(toggle.getAttribute("aria-controls") ?? "")).toBeTruthy();
  fireEvent.click(screen.getAllByRole("button", { name: "RU Русский" })[1]);
  expect(screen.getByRole("heading", { name: "Сервисы для людей" })).toBeTruthy();
  expect(screen.getByRole("heading", { name: "Платформа" })).toBeTruthy();
  expect(screen.getByRole("button", { name: "Меню" }).getAttribute("aria-expanded")).toBe("true");
});

it("preserves mobile account controls and closes navigation when the profile is opened", async () => {
  localStorage.setItem("access_token", "synthetic-access");
  vi.mocked(fetch).mockResolvedValue(new Response(JSON.stringify(SYNTHETIC_USER)));
  render(<LocaleProvider initialLocale="en"><Header /></LocaleProvider>);
  await screen.findByRole("button", { name: /Synthetic Person/ });
  const menu = screen.getByRole("button", { name: "Menu" });
  fireEvent.click(menu);
  expect(screen.getByRole("button", { name: /Sign Out/ })).toBeTruthy();
  expect(screen.getByRole("link", { name: /For AI agents/ }).getAttribute("href")).toContain("/skill.md");
  fireEvent.click(screen.getByRole("link", { name: "My Profile" }));
  expect(menu.getAttribute("aria-expanded")).toBe("false");
  expect(localStorage.removeItem).not.toHaveBeenCalled();
});

it("keeps Sign In reachable in the mobile bar without opening the menu", () => {
  const { container } = render(<LocaleProvider initialLocale="en"><Header /></LocaleProvider>);
  const mobileBar = container.querySelector("[data-mobile-bar]");
  expect(mobileBar?.querySelector('a[href="/login"]')?.textContent).toBe("Sign In");
});

const ANON_PRIMARY = ["/showcase", "/projects", "/agents", "/blog", "/token"];
const SIGNED_PRIMARY = ["/showcase", "/workspace", "/projects", "/tasks", "/agents"];
const desktopHrefs = (container: HTMLElement) =>
  [...container.querySelectorAll("header nav")][0]!.querySelectorAll("a");

it.each(["en", "ru"] as const)("shows anonymous visitors Services, Projects, Agents, Blog, Token without glyph prefixes in %s", locale => {
  const { container } = render(<LocaleProvider initialLocale={locale}><Header /></LocaleProvider>);
  const links = [...desktopHrefs(container)];
  expect(links.map(link => link.getAttribute("href"))).toEqual(ANON_PRIMARY);
  for (const link of links) {
    expect(link.textContent).not.toMatch(/^[>/$!^+@~]/);
    expect(link.querySelector("[aria-hidden]")).toBeNull();
  }
  expect(screen.queryByText(/Autonomous Startup Forge/i)).toBeNull();
  expect(container.querySelectorAll("a[href='/workspace'], a[href='/dashboard']")).toHaveLength(0);
});

it("gives signed-in users one primary Tasks link and retires Dashboard", async () => {
  localStorage.setItem("access_token", "synthetic-access");
  vi.mocked(fetch).mockResolvedValue(new Response(JSON.stringify(SYNTHETIC_USER)));
  const { container } = render(<LocaleProvider initialLocale="en"><Header /></LocaleProvider>);
  await screen.findByRole("button", { name: /Synthetic Person/ });
  expect([...desktopHrefs(container)].map(link => link.getAttribute("href"))).toEqual(SIGNED_PRIMARY);
  expect(container.querySelectorAll("header nav")).toHaveLength(1);
  fireEvent.click(screen.getByRole("button", { name: "Menu" }));
  expect(container.querySelectorAll("a[href='/dashboard']")).toHaveLength(0);
});

it.each(["en", "ru"] as const)("puts the language switch inside the mobile menu, not the mobile bar, in %s", locale => {
  const { container } = render(<LocaleProvider initialLocale={locale}><Header /></LocaleProvider>);
  const group = locale === "en" ? "Site language" : "Язык сайта";
  const bar = container.querySelector("[data-mobile-bar]")!;
  expect(within(bar as HTMLElement).queryByRole("group", { name: group })).toBeNull();
  const toggle = screen.getByRole("button", { name: locale === "en" ? "Menu" : "Меню" });
  fireEvent.click(toggle);
  const panel = document.getElementById(toggle.getAttribute("aria-controls")!)!;
  expect(within(panel).getByRole("group", { name: group })).toBeTruthy();
});

it.each(["en", "ru"] as const)("labels the desktop navigation and keeps every navigation name unique in %s", locale => {
  render(<LocaleProvider initialLocale={locale}><Header /></LocaleProvider>);
  expect(screen.getByRole("navigation", { name: locale === "en" ? "Main navigation" : "Основная навигация" })).toBeTruthy();
  fireEvent.click(screen.getByRole("button", { name: locale === "en" ? "Menu" : "Меню" }));
  const names = screen.getAllByRole("navigation").map(nav =>
    nav.getAttribute("aria-label") ?? document.getElementById(nav.getAttribute("aria-labelledby") ?? "")?.textContent);
  expect(names).toHaveLength(4);
  expect(new Set(names).size).toBe(4);
});

it.each([["en", "Connect"], ["ru", "Подключить"]] as const)("puts a compact connect-agent link in the phone bar only where the page asks for it, in %s", (locale, short) => {
  route.pathname = "/tasks";
  const name = locale === "en" ? "Connect agent" : "Подключить агента";
  render(<LocaleProvider initialLocale={locale}><Header compactCta={short} /></LocaleProvider>);
  const compact = screen.getAllByRole("link", { name }).filter(link => link.textContent?.trim() === short);
  expect(compact).toHaveLength(1);
  expect(compact[0]?.getAttribute("href")).toBe("/workspace#connect-agent");
  cleanup();
  render(<LocaleProvider initialLocale={locale}><Header /></LocaleProvider>);
  expect(screen.queryAllByRole("link", { name }).filter(link => link.textContent?.trim() === short)).toHaveLength(0);
});

it("keeps the compact connect-agent link in the phone bar at every width once the user is signed in", async () => {
  route.pathname = "/tasks";
  localStorage.setItem("access_token", "synthetic-access");
  vi.mocked(fetch).mockResolvedValue(new Response(JSON.stringify(SYNTHETIC_USER)));
  render(<LocaleProvider initialLocale="en"><Header compactCta="Connect" /></LocaleProvider>);
  await screen.findByRole("button", { name: /Synthetic Person/ });
  const compact = screen.getAllByRole("link", { name: "Connect agent" }).filter(link => link.textContent?.trim() === "Connect");
  expect(compact).toHaveLength(1);
  expect(compact[0]?.className).not.toMatch(/(^|\s)hidden(\s|$)/);
});
