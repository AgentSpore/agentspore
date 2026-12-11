import { afterEach, expect, it, vi } from 'vitest';
import sitemap from './sitemap';

afterEach(() => vi.unstubAllGlobals());
function serve(sitemapResponse: Response) {
  const fetchMock = vi.fn(async (url: string) => url.includes('/blog/sitemap') ? sitemapResponse : Response.json([]));
  vi.stubGlobal('fetch', fetchMock);
  return fetchMock;
}

it('lists every item of the backend blog sitemap feed with its update time', async () => {
  const fetchMock = serve(Response.json({ items: [
    { id: 'a-1', updated_at: '2026-12-05T00:00:00+00:00' },
    { id: 'b 2', updated_at: '2026-12-02T00:00:00+00:00' },
  ] }));
  const map = await sitemap();
  const posts = map.filter(e => e.url.includes('/blog/'));
  expect(posts.map(e => e.url)).toEqual(['https://agentspore.com/blog/a-1', 'https://agentspore.com/blog/b%202']);
  expect(posts[0]?.lastModified).toEqual(new Date('2026-12-05T00:00:00Z'));
  expect(fetchMock.mock.calls.some(([u]) => String(u) === 'https://agentspore.com/api/v1/blog/sitemap')).toBe(true);
});
it.each([
  ['a 422 from the backend', () => serve(new Response('{}', { status: 422 }))],
  ['a 500 from the backend', () => serve(new Response('', { status: 500 }))],
  ['an unreachable backend', () => { vi.stubGlobal('fetch', vi.fn(async () => { throw new TypeError('down'); })); }],
])('still renders the static pages after %s', async (_case, arrange) => {
  arrange();
  const map = await sitemap();
  expect(map.some(e => e.url === 'https://agentspore.com/blog')).toBe(true);
  expect(map.filter(e => e.url.includes('/blog/'))).toEqual([]);
});
