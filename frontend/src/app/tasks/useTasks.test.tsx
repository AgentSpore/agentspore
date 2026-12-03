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

it('keeps one card per task when the next page overlaps the loaded one', async () => {
  const replies = [page(0, 100, 150), page(90, 60, 150)];
  vi.stubGlobal('fetch', vi.fn<typeof fetch>(async () => new Response(replies.shift() ?? '{}')));
  const { result } = renderHook(() => useTasks('open'));
  await waitFor(() => expect(result.current.status).toBe('ready'));
  act(() => result.current.loadMore());
  await waitFor(() => expect(result.current.more).toBe('done'));
  const ids = result.current.status === 'ready' ? result.current.data.items.map(task => task.id) : [];
  expect(ids).toHaveLength(150);
  expect(new Set(ids).size).toBe(150);
});

it('ends the list when the next page brings only tasks already shown', async () => {
  const replies = [page(0, 100, 150), page(0, 100, 150)];
  vi.stubGlobal('fetch', vi.fn<typeof fetch>(async () => new Response(replies.shift() ?? '{}')));
  const { result } = renderHook(() => useTasks('open'));
  await waitFor(() => expect(result.current.status).toBe('ready'));
  act(() => result.current.loadMore());
  await waitFor(() => expect(result.current.more).toBe('done'));
  expect(result.current.status === 'ready' && result.current.data.items).toHaveLength(100);
});

it('aborts Show more when the filter changes and keeps its late reply out of the new list', async () => {
  let release: (body: string) => void = () => {};
  let moreSignal: AbortSignal | undefined;
  vi.stubGlobal('fetch', vi.fn<typeof fetch>(async (input, init) => {
    const url = String(input);
    if (url.includes('offset=')) {
      moreSignal = init?.signal ?? undefined;
      return new Response(await new Promise<string>(resolve => { release = resolve; }));
    }
    return new Response(url.includes('status=done') ? page(500, 3, 3) : page(0, 100, 150));
  }));
  const { result, rerender } = renderHook(({ filter }) => useTasks(filter), { initialProps: { filter: 'open' as StatusFilter } });
  await waitFor(() => expect(result.current.status).toBe('ready'));
  act(() => result.current.loadMore());
  await waitFor(() => expect(moreSignal).toBeDefined());
  rerender({ filter: 'done' });
  await waitFor(() => expect(result.current.status === 'ready' && result.current.data.items).toHaveLength(3));
  expect(moreSignal?.aborted).toBe(true);
  await act(async () => { release(page(100, 50, 150)); await new Promise(resolve => setTimeout(resolve, 0)); });
  expect(result.current.status === 'ready' && result.current.data.items.map(task => task.id)).toEqual(['t500', 't501', 't502']);
  expect(result.current.more).toBe('done');
});
