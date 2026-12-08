// @vitest-environment jsdom
import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import { fetchWithAuth } from './auth';
import { getConsentsRequired, parseConsentsRequired } from './consentsRequired';

beforeEach(() => {
  const store = new Map<string, string>([['access_token', 'tok-a']]);
  vi.stubGlobal('localStorage', { getItem: (k: string) => store.get(k) ?? null, setItem: (k: string, v: string) => { store.set(k, v); }, removeItem: (k: string) => { store.delete(k); } });
});
afterEach(() => vi.unstubAllGlobals());

it('reads consents_required only from a list of text', () => {
  expect(parseConsentsRequired({ consents_required: ['terms', 4, 'consent-processing'] })).toEqual(['terms', 'consent-processing']);
  expect(parseConsentsRequired({ id: 1 })).toBeNull();
  expect(parseConsentsRequired({ consents_required: 'terms' })).toBeNull();
  expect(parseConsentsRequired(null)).toBeNull();
});

it('an auth/me read made through fetchWithAuth shares the list for that token and adds no request', async () => {
  const fetchMock = vi.fn<typeof fetch>(async () => new Response(JSON.stringify({ consents_required: ['terms'] }), { status: 200 }));
  vi.stubGlobal('fetch', fetchMock);
  await fetchWithAuth('http://api.test/api/v1/auth/me');
  await vi.waitFor(() => expect(getConsentsRequired()).toEqual({ token: 'tok-a', docs: ['terms'] }));
  expect(fetchMock).toHaveBeenCalledTimes(1);
});

it('other reads leave the list alone and a body that cannot be cloned is ignored', async () => {
  vi.stubGlobal('fetch', vi.fn(async () => ({ ok: true, status: 200, json: async () => ({ consents_required: ['privacy'] }) }) as Response));
  await fetchWithAuth('http://api.test/api/v1/auth/me');
  await fetchWithAuth('http://api.test/api/v1/users/me/payouts');
  expect(getConsentsRequired()?.docs).not.toContain('privacy');
});
