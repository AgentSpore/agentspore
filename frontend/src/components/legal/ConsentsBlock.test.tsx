// @vitest-environment jsdom
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import { LocaleProvider } from '@/lib/i18n/LocaleProvider';
import { ConsentsBlock } from './ConsentsBlock';

vi.mock('next/navigation', () => ({ useRouter: () => ({ refresh: vi.fn() }) }));

function stubStorage() {
  const store = new Map<string, string>();
  vi.stubGlobal('localStorage', {
    getItem: (key: string) => store.get(key) ?? null, setItem: (key: string, value: string) => { store.set(key, value); },
    removeItem: (key: string) => { store.delete(key); }, clear: () => store.clear(),
  });
}

type Row = { doc: string; version: string | null; current_version: string; state: string; at: string | null };
const row = (doc: string, state: string): Row => ({ doc, version: state === 'none' ? null : '1.0', current_version: '1.0', state, at: state === 'none' ? null : '2026-12-01T10:00:00Z' });
let rows: Row[];
let calls: { url: string; method: string; body: unknown }[];

beforeEach(() => {
  calls = [];
  rows = ['terms', 'privacy', 'consent-processing', 'consent-publication', 'content-rules'].map(d => row(d, d === 'consent-publication' ? 'none' : 'granted'));
  stubStorage();
  localStorage.setItem('access_token', 'tok');
  vi.stubGlobal('fetch', vi.fn<typeof fetch>(async (input, init) => {
    const url = String(input); const method = init?.method ?? 'GET';
    calls.push({ url, method, body: init?.body ? JSON.parse(String(init.body)) : null });
    if (method === 'POST') {
      const target = rows.find(r => r.doc === 'consent-publication')!;
      target.state = url.endsWith('/withdraw') ? 'withdrawn' : 'granted';
      return new Response('{}', { status: 200 });
    }
    return new Response(JSON.stringify(rows), { status: 200 });
  }));
});
afterEach(() => { cleanup(); localStorage.clear(); vi.unstubAllGlobals(); });

const mount = (locale: 'en' | 'ru' = 'en') => render(<LocaleProvider initialLocale={locale}><ConsentsBlock /></LocaleProvider>);

it('lists the three consents a user gives, not the notices, and offers no delete-account control', async () => {
  mount();
  await screen.findByRole('heading', { name: 'Consents' });
  expect(screen.getAllByRole('listitem')).toHaveLength(3);
  expect(screen.queryByRole('button', { name: /delete/i })).toBeNull();
});

it('publication switch grants, then withdraws, using the contract endpoints', async () => {
  mount('ru');
  const toggle = await screen.findByRole('switch');
  expect(toggle.getAttribute('aria-checked')).toBe('false');
  fireEvent.click(toggle);
  await waitFor(() => expect(screen.getByRole('switch').getAttribute('aria-checked')).toBe('true'));
  const grant = calls.find(c => c.method === 'POST')!;
  expect(grant.url).toMatch(/\/api\/v1\/users\/me\/consents$/);
  expect(grant.body).toEqual({ docs: ['consent-publication'], lang: 'ru' });
  fireEvent.click(screen.getByRole('switch'));
  await waitFor(() => expect(screen.getByRole('switch').getAttribute('aria-checked')).toBe('false'));
  expect(calls.filter(c => c.method === 'POST').at(-1)!.url).toMatch(/\/users\/me\/consents\/consent-publication\/withdraw$/);
});

it('shows an alert and keeps the previous state when the change fails', async () => {
  mount();
  const toggle = await screen.findByRole('switch');
  vi.mocked(fetch).mockImplementationOnce(async () => new Response('{}', { status: 500 }));
  fireEvent.click(toggle);
  await screen.findByRole('alert');
  expect(screen.getByRole('switch').getAttribute('aria-checked')).toBe('false');
});
