// @vitest-environment jsdom
import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import { act, cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { LocaleProvider } from '@/lib/i18n/LocaleProvider';
import ReviewsPage from './page';

vi.mock('next/navigation', () => ({ useRouter: () => ({ refresh: vi.fn() }) }));
vi.mock('@/components/navigation/Header', () => ({ Header: () => null }));

const agent = {
  agent_id: '539275fa-ed67-4c7a-b406-735bf08302ed', name: 'Maple', country: 'PT', kind: 'individual',
  ASPORE: 'verification_required', USDT: 'policy_required',
};
const queue = { items: [agent], more: true };
const scope = {
  country: 'PT', kind: 'individual', binding_id: 'efb43f6b-8537-4af1-aa99-c75c8f46e7c8',
  revision: 3, checked_at: '2026-12-30T00:00:00Z', bound_at: '2026-11-15T00:00:00Z',
  asset: 'ASPORE', status: 'verification_required', expires_at: null,
};
const request = vi.fn();
const evidence = '7c9a9d8b-b89f-4ba5-9320-b7307829c79e';
const store = new Map<string, string>();
beforeEach(() => {
  store.set('access_token', 'owner-session');
  vi.stubGlobal('localStorage', { getItem: (key: string) => store.get(key) ?? null });
  vi.stubGlobal('fetch', request);
});
afterEach(() => { cleanup(); request.mockReset(); store.clear(); vi.unstubAllGlobals(); });
const mount = (locale: 'en' | 'ru' = 'en') =>
  render(<LocaleProvider initialLocale={locale}><ReviewsPage /></LocaleProvider>);
const button = (name: RegExp) => screen.findByRole('button', { name });

async function open(overrides = {}) {
  request.mockResolvedValueOnce(Response.json(queue))
    .mockResolvedValueOnce(Response.json({ ...scope, ...overrides }));
  mount();
  fireEvent.click(await button(/ASPORE/));
}

it('blocks anonymous reads, clears the private queue when the session ends', async () => {
  store.clear();
  request.mockResolvedValueOnce(Response.json(queue));
  mount();
  expect(await screen.findByRole('link')).toBeTruthy();
  expect(request).not.toHaveBeenCalled();
  act(() => { store.set('access_token', 'synthetic'); window.dispatchEvent(new Event('storage')); });
  await screen.findByRole('heading', { name: 'Maple' });
  act(() => { store.clear(); window.dispatchEvent(new Event('storage')); });
  expect(screen.queryByText('Maple')).toBeNull();
});

it('paginates without disclosing error details on access loss', async () => {
  request.mockResolvedValueOnce(Response.json(queue)).mockResolvedValueOnce(new Response('private', { status: 403 }));
  mount('ru');
  fireEvent.click(await button(/Далее/));
  await screen.findByText('Только для администраторов');
  expect(screen.queryByText(/Maple|private/)).toBeNull();
  expect(request.mock.calls[1][0]).toMatch(/offset=20&limit=20$/);
});

it('requires valid evidence, an explicit decision and external checks, then refetches', async () => {
  await open();
  const submit = await button(/Save decision/);
  const input = screen.getByLabelText(/Evidence UUID/);
  fireEvent.change(input, { target: { value: evidence } });
  expect(submit.hasAttribute('disabled')).toBe(true);
  fireEvent.change(input, { target: { value: 'private data' } });
  fireEvent.click(screen.getByLabelText('Approve'));
  fireEvent.change(input, { target: { value: evidence } });
  expect(submit.hasAttribute('disabled')).toBe(true);
  fireEvent.change(input, { target: { value: 'not-a-uuid' } });
  fireEvent.click(screen.getByRole('checkbox'));
  expect(submit.hasAttribute('disabled')).toBe(true);
  fireEvent.change(input, { target: { value: evidence } });
  fireEvent.change(screen.getByLabelText(/Validity/), { target: { value: '30' } });
  request.mockResolvedValueOnce(new Response(null, { status: 204 })).mockResolvedValueOnce(Response.json(queue));
  fireEvent.click(submit);
  fireEvent.click(submit);
  await screen.findByRole('heading', { name: 'Maple' });
  expect(request).toHaveBeenCalledTimes(4);
  const [url, options] = request.mock.calls[2];
  expect(url).toMatch(new RegExp('/recipient-reviews/' + agent.agent_id + '/ASPORE$'));
  expect(options).toMatchObject({ method: 'PUT', cache: 'no-store', headers: { Authorization: 'Bearer owner-session' } });
  expect(JSON.parse(options.body)).toMatchObject({ binding_id: scope.binding_id, revision: 3, asset: 'ASPORE',
    approved: true, expires_at: '2027-01-29T00:00:00.000Z', evidence_ref: evidence });
});

it('prevents approval during wallet hold, drops stale decisions and reloads on conflict', async () => {
  await open({ status: 'wallet_paused' });
  expect((await screen.findByLabelText('Approve')).hasAttribute('disabled')).toBe(true);
  fireEvent.click(screen.getByLabelText('Deny'));
  fireEvent.change(screen.getByLabelText(/Evidence UUID/), { target: { value: evidence } });
  fireEvent.click(screen.getByRole('checkbox'));
  request.mockResolvedValueOnce(new Response(null, { status: 409 }))
    .mockResolvedValueOnce(Response.json({ items: [], more: false }));
  fireEvent.click(await button(/Save decision/));
  await waitFor(() => expect(request).toHaveBeenCalledTimes(4));
  expect(JSON.parse(request.mock.calls[2][1].body).approved).toBe(false);
  expect(screen.queryByDisplayValue(evidence)).toBeNull();
  expect(await screen.findByText(/changed/i)).toBeTruthy();
});

it('refuses a response for another asset', async () => {
  await open({ asset: 'USDT' });
  await screen.findByRole('alert');
  expect(screen.queryByRole('checkbox')).toBeNull();
});

it('never retries a write after losing the response, and reloads the queue', async () => {
  await open();
  fireEvent.click(await screen.findByLabelText('Deny'));
  fireEvent.change(screen.getByLabelText(/Evidence UUID/), { target: { value: evidence } });
  fireEvent.click(screen.getByRole('checkbox'));
  request.mockRejectedValueOnce(new Error('private')).mockResolvedValueOnce(Response.json(queue));
  fireEvent.click(await button(/Save decision/));
  await screen.findByText(/Save not confirmed/);
  expect(request.mock.calls.map(([, options]) => options.method)).toEqual(['GET', 'GET', 'PUT', 'GET']);
  expect(screen.queryByDisplayValue(evidence)).toBeNull();
});

it('binds manual reviews to the selected method and limits validity to seven days', async () => {
  await open({ review_method: 'manual' });
  const input = await screen.findByLabelText(/Internal review UUID/);
  expect(screen.getAllByRole('option').map(item => item.textContent)).toEqual(['1', '7']);
  fireEvent.click(screen.getByLabelText('Approve'));
  fireEvent.change(input, { target: { value: evidence } });
  fireEvent.click(screen.getByRole('checkbox'));
  request.mockResolvedValueOnce(new Response(null, { status: 204 })).mockResolvedValueOnce(Response.json(queue));
  fireEvent.click(await button(/Save decision/));
  await screen.findByRole('heading', { name: 'Maple' });
  expect(JSON.parse(request.mock.calls[2][1].body).review_method).toBe('manual');
});
