// @vitest-environment jsdom
import { renderHook, waitFor } from '@testing-library/react';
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
