import { afterEach, expect, it, vi } from 'vitest';
import { read, change } from './api';

const id = 'feed0000-0000-4000-8000-000000000001';
const row = { id, title: 'Prototype', repo_name: 'demo', role: 'reader' };
afterEach(() => vi.unstubAllGlobals());

it('keeps queries and identity out of URLs and rejects redirects', async () => {
  const request = vi.fn<(url: string, init: RequestInit) => Promise<Response>>().mockResolvedValue(Response.json([row]));
  vi.stubGlobal('fetch',request);
  expect(await read('fixture',{kind:'catalog',query:'Prototype'},0,new AbortController().signal)).toEqual([row]);
  const [url,init] = request.mock.calls[0];
  expect(url).toMatch(/private-projects\/search\?offset=0$/);
  expect(init).toMatchObject({method:'POST',cache:'no-store',redirect:'error',body:'{"query":"Prototype"}'});
});

it('fails closed on unknown roles, malformed IDs and mismatched detail', async () => {
  for (const payload of [{...row,role:'admin'},{...row,id:'../foo'},{...row,id:id.replace('1','2')}]) {
    vi.stubGlobal('fetch',async () => Response.json(payload));
    await expect(read('fixture',{kind:'detail',id},0,new AbortController().signal)).rejects.toThrow();
  }
});

it('never submits invalid identifiers or reflects error bodies', async () => {
  const request = vi.fn(async () => new Response('private failure',{status:404}));
  vi.stubGlobal('fetch',request);
  const signal = new AbortController().signal;
  await expect(change('fixture',{kind:'invite',project:id,id:'invalid'},signal)).rejects.toThrow();
  expect(request).not.toHaveBeenCalled();
  await expect(change('fixture',{kind:'accept',id},signal)).rejects.toThrow(/^unavailable$/);
});

it('preserves legacy actions without confusing cancelled invitations and revoked access', async () => {
  const events = ['cancelled', 'access_revoked', 'revoked'].map(action => ({
    id, user_id: id, action, occurred_at: '2026-12-31T04:00:00Z',
  }));
  vi.stubGlobal('fetch', async () => Response.json(events));
  expect(await read('fixture', {kind: 'audit', id}, 0, new AbortController().signal)).toEqual(events);
});
