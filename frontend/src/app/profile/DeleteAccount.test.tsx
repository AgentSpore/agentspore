// @vitest-environment jsdom
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import { DeleteAccount } from './DeleteAccount';
import { LocaleProvider } from '@/lib/i18n/LocaleProvider';
import { accountDeletionMessages } from '@/lib/i18n/accountDeletion';

const push = vi.fn();
vi.mock('next/navigation', () => ({ useRouter: () => ({ push, replace: vi.fn(), prefetch: vi.fn() }) }));
const EMAIL = 'Owner@Example.invalid';

beforeEach(() => {
  const values = new Map<string, string>([['access_token', 'synthetic-session']]);
  vi.stubGlobal('localStorage', { getItem: (k: string) => values.get(k) ?? null, setItem: (k: string, v: string) => { values.set(k, v); }, removeItem: (k: string) => { values.delete(k); } });
});
afterEach(() => { cleanup(); push.mockReset(); vi.unstubAllGlobals(); });

const mount = (locale: 'en' | 'ru' = 'en') => render(<LocaleProvider initialLocale={locale}><DeleteAccount email={EMAIL} /></LocaleProvider>);
const stub = (response: () => Response | Promise<Response>) => {
  const fetchMock = vi.fn(async () => response());
  vi.stubGlobal('fetch', fetchMock);
  return fetchMock;
};
async function confirmDeletion(locale: 'en' | 'ru' = 'en') {
  const t = accountDeletionMessages[locale];
  fireEvent.change(screen.getByLabelText(t.label), { target: { value: ` ${EMAIL.toLowerCase()} ` } });
  fireEvent.click(screen.getByRole('button', { name: t.button }));
  fireEvent.click(await screen.findByRole('button', { name: t.confirmButton }));
}

it('does not fetch on render and keeps the button disabled until the email matches', () => {
  const fetchMock = stub(() => new Response(null, { status: 204 }));
  mount();
  const t = accountDeletionMessages.en;
  const button = screen.getByRole('button', { name: t.button }) as HTMLButtonElement;
  expect(button.disabled).toBe(true);
  fireEvent.change(screen.getByLabelText(t.label), { target: { value: 'other@example.invalid' } });
  expect(button.disabled).toBe(true);
  fireEvent.change(screen.getByLabelText(t.label), { target: { value: ' owner@example.invalid ' } });
  expect(button.disabled).toBe(false);
  expect(button.className).toContain('min-h-11');
  expect(fetchMock).not.toHaveBeenCalled();
});

it('asks for a second confirmation, focuses it and can cancel', async () => {
  const fetchMock = stub(() => new Response(null, { status: 204 }));
  mount();
  const t = accountDeletionMessages.en;
  fireEvent.change(screen.getByLabelText(t.label), { target: { value: EMAIL } });
  fireEvent.click(screen.getByRole('button', { name: t.button }));
  const confirm = await screen.findByRole('button', { name: t.confirmButton });
  expect(document.activeElement).toBe(confirm);
  expect(fetchMock).not.toHaveBeenCalled();
  fireEvent.click(screen.getByRole('button', { name: t.cancel }));
  expect(screen.queryByRole('button', { name: t.confirmButton })).toBeNull();
  expect(document.activeElement).toBe(screen.getByRole('button', { name: t.button }));
});

it('on 204 sends the typed email, clears the session and goes home', async () => {
  const fetchMock = stub(() => new Response(null, { status: 204 }));
  mount();
  await confirmDeletion();
  await waitFor(() => expect(push).toHaveBeenCalledWith('/?account=deleted'));
  const [url, init] = fetchMock.mock.calls[0] as unknown as [string, RequestInit];
  expect(url).toMatch(/\/api\/v1\/users\/me$/);
  expect(init.method).toBe('DELETE');
  expect(JSON.parse(String(init.body))).toEqual({ confirm: EMAIL.toLowerCase() });
  expect(localStorage.getItem('access_token')).toBeNull();
});

it.each(['en', 'ru'] as const)('shows the payout_pending message in %s and keeps the session', async (locale) => {
  stub(() => Response.json({ detail: { reason_code: 'payout_pending' } }, { status: 409 }));
  mount(locale);
  await confirmDeletion(locale);
  expect((await screen.findByRole('alert')).textContent).toContain(accountDeletionMessages[locale].payoutPending);
  expect(push).not.toHaveBeenCalled();
  expect(localStorage.getItem('access_token')).toBe('synthetic-session');
});

it.each(['en', 'ru'] as const)('shows the confirm_mismatch message in %s', async (locale) => {
  stub(() => Response.json({ detail: { reason_code: 'confirm_mismatch' } }, { status: 422 }));
  mount(locale);
  await confirmDeletion(locale);
  expect((await screen.findByRole('alert')).textContent).toContain(accountDeletionMessages[locale].mismatch);
});

it('shows a network error and allows retry', async () => {
  vi.stubGlobal('fetch', vi.fn(async () => { throw new TypeError('offline'); }));
  mount();
  await confirmDeletion();
  expect((await screen.findByRole('alert')).textContent).toContain(accountDeletionMessages.en.network);
  expect(push).not.toHaveBeenCalled();
});

it.each(['en', 'ru'] as const)('shows the unavailable message in %s on a server error', async (locale) => {
  stub(() => new Response('boom', { status: 500 }));
  mount(locale);
  await confirmDeletion(locale);
  expect((await screen.findByRole('alert')).textContent).toContain(accountDeletionMessages[locale].unavailable);
  expect(localStorage.getItem('access_token')).toBe('synthetic-session');
});

it('clears the dead session on 401 instead of saying try later', async () => {
  stub(() => new Response('{}', { status: 401 }));
  mount();
  await confirmDeletion();
  await waitFor(() => expect(localStorage.getItem('access_token')).toBeNull());
  expect(push).not.toHaveBeenCalled();
});

it('keeps a fresh session from another tab when a 401 arrives for the old one', async () => {
  stub(() => { localStorage.setItem('access_token', 'fresh-session'); return new Response('{}', { status: 401 }); });
  mount();
  await confirmDeletion();
  await waitFor(() => expect(fetch).toHaveBeenCalled());
  await new Promise(resolve => setTimeout(resolve, 50));
  expect(localStorage.getItem('access_token')).toBe('fresh-session');
  expect(push).not.toHaveBeenCalled();
});
