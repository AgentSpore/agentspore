// @vitest-environment jsdom
import { act, cleanup, renderHook } from '@testing-library/react';
import { afterEach, expect, it, vi } from 'vitest';
import { interval, usePrivateRead } from './usePrivateRead';

const id = 'feed0000-0000-4000-8000-000000000001';
const row = { id, title: 'Prototype', repo_name: 'demo', role: 'reader' };
afterEach(() => { cleanup(); vi.unstubAllGlobals(); vi.useRealTimers(); });

it('drops private content on revocation without counting checks as opens', async () => {
  vi.useFakeTimers();
  const fetcher = vi.fn().mockResolvedValueOnce(Response.json(row))
    .mockResolvedValueOnce(new Response(null, {status:204}))
    .mockResolvedValueOnce(new Response(null, {status:404}));
  vi.stubGlobal('fetch', fetcher);
  const {result} = renderHook(() => usePrivateRead('fixture', {kind:'detail',id}));
  await act(async () => vi.advanceTimersByTimeAsync(interval + 1));
  expect(result.current.result).toEqual({rows:[row]});
  expect(fetcher.mock.calls[1][0]).toMatch(/\/access$/);
  await act(async () => vi.advanceTimersByTimeAsync(interval));
  expect(result.current.result).toEqual({error:'unavailable'});
  expect(fetcher.mock.calls[2][0]).toMatch(/\/access$/);
});
