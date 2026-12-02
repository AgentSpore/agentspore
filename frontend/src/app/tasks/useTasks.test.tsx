// @vitest-environment jsdom
import { act, renderHook, waitFor } from '@testing-library/react';
import { afterEach, expect, it, vi } from 'vitest';
import { type StatusFilter, useTasks } from './tasks';

afterEach(() => { vi.unstubAllGlobals(); });

it('asks the server for the chosen status, not for the unfiltered page', async () => {
  const fetchMock = vi.fn<typeof fetch>(async () => new Response('{}', { status: 503 }));
  vi.stubGlobal('fetch', fetchMock);
  const { result, rerender } = renderHook(({ filter }) => useTasks(filter), { initialProps: { filter: 'all' as StatusFilter } });
  await waitFor(() => expect(result.current.status).toBe('failed'));
  expect(String(fetchMock.mock.calls.at(-1)?.[0])).toMatch(/\/api\/v1\/tasks\?limit=100$/);
  rerender({ filter: 'in_review' });
  await waitFor(() => expect(fetchMock.mock.calls.length).toBe(2));
  expect(String(fetchMock.mock.calls.at(-1)?.[0])).toMatch(/\/api\/v1\/tasks\?limit=100&status=in_review$/);
});

const row = (n: number) => ({ id: `t${n}`, title: `Task ${n}`, status: 'open', points: { min: 1, max: 2 }, project: { id: 'p' }, review: { state: 'none' } });
const page = (from: number, size: number, total: number) =>
  JSON.stringify({ items: Array.from({ length: size }, (_, i) => row(from + i)), total, counts: { open: total, taken: 0, in_review: 0, done: 0 }, limit: 100, offset: from });

it('appends the next page from the offset, keeps the loaded ones on a failed page, and stops once every task is loaded', async () => {
  const replies = [page(0, 100, 150), '{}', page(100, 50, 150)];
  const fetchMock = vi.fn<typeof fetch>(async () => new Response(replies.shift() ?? '{}', { status: replies.length === 1 ? 503 : 200 }));
  vi.stubGlobal('fetch', fetchMock);
  const { result } = renderHook(() => useTasks('open'));
  await waitFor(() => expect(result.current.status).toBe('ready'));
  expect(result.current.more).toBe('idle');
  act(() => result.current.loadMore());
  await waitFor(() => expect(result.current.more).toBe('failed'));
  expect(result.current.status === 'ready' && result.current.data.items).toHaveLength(100);
  expect(String(fetchMock.mock.calls.at(-1)?.[0])).toMatch(/\/api\/v1\/tasks\?limit=100&status=open&offset=100$/);
  act(() => result.current.loadMore());
  await waitFor(() => expect(result.current.more).toBe('done'));
  expect(result.current.status === 'ready' && result.current.data.items.map(task => task.id).at(-1)).toBe('t149');
});
