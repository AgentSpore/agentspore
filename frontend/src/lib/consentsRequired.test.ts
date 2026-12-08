// @vitest-environment jsdom
import { afterEach, beforeEach, expect, it, vi } from 'vitest';

const ME = 'http://api.test/api/v1/auth/me';
const json = (body: unknown, status = 200) => new Response(JSON.stringify(body), { status });
let fetchWithAuth: typeof import('./auth').fetchWithAuth;
let store: typeof import('./consentsRequired');

beforeEach(async () => {
  vi.resetModules();
  const data = new Map<string, string>([['access_token', 'tok-a'], ['refresh_token', 'ref-a']]);
  vi.stubGlobal('localStorage', { getItem: (k: string) => data.get(k) ?? null, setItem: (k: string, v: string) => { data.set(k, v); }, removeItem: (k: string) => { data.delete(k); } });
  ({ fetchWithAuth } = await import('./auth'));
  store = await import('./consentsRequired');
});
afterEach(() => vi.unstubAllGlobals());

const tick = () => new Promise(resolve => setTimeout(resolve, 10));

it('reads consents_required only from a list of text', () => {
  expect(store.parseConsentsRequired({ consents_required: ['terms', 4, 'consent-processing'] })).toEqual(['terms', 'consent-processing']);
  expect(store.parseConsentsRequired({ id: 1 })).toBeNull();
  expect(store.parseConsentsRequired({ consents_required: 'terms' })).toBeNull();
  expect(store.parseConsentsRequired(null)).toBeNull();
});

it('an auth/me read made through fetchWithAuth shares the list for that token and adds no request', async () => {
  const fetchMock = vi.fn<typeof fetch>(async () => json({ consents_required: ['terms'] }));
  vi.stubGlobal('fetch', fetchMock);
  await fetchWithAuth(ME);
  await vi.waitFor(() => expect(store.getConsentsRequired()).toEqual({ token: 'tok-a', docs: ['terms'] }));
  expect(fetchMock).toHaveBeenCalledTimes(1);
});

it('a read of any other URL leaves the list alone even when its body carries the field', async () => {
  vi.stubGlobal('fetch', vi.fn<typeof fetch>(async () => json({ consents_required: ['privacy'] })));
  await fetchWithAuth('http://api.test/api/v1/users/me/payouts');
  await tick();
  expect(store.getConsentsRequired()).toBeNull();
});

it('a failed read and an unreadable body leave the list alone', async () => {
  vi.stubGlobal('fetch', vi.fn<typeof fetch>(async () => json({ consents_required: ['terms'] }, 500)));
  await fetchWithAuth(ME);
  vi.stubGlobal('fetch', vi.fn<typeof fetch>(async () => new Response('not json', { status: 200 })));
  await fetchWithAuth(ME);
  await tick();
  expect(store.getConsentsRequired()).toBeNull();
});

it('after a 401 and a refresh the list is published under the new token', async () => {
  const calls: string[] = [];
  vi.stubGlobal('fetch', vi.fn<typeof fetch>(async (input, init) => {
    const url = String(input);
    calls.push(url);
    if (url.endsWith('/api/v1/auth/refresh')) return json({ access_token: 'tok-b', refresh_token: 'ref-b' });
    return new Headers(init?.headers).get('Authorization') === 'Bearer tok-b' ? json({ consents_required: ['consent-processing'] }) : json({}, 401);
  }));
  await fetchWithAuth(ME);
  await vi.waitFor(() => expect(store.getConsentsRequired()).toEqual({ token: 'tok-b', docs: ['consent-processing'] }));
  expect(calls).toHaveLength(3);
});
