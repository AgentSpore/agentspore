import { afterEach, expect, it, vi } from 'vitest';
import sitemap from './sitemap';

afterEach(() => vi.unstubAllGlobals());
function serve(posts: unknown) {
  const fetchMock = vi.fn(async (url: string) => url.includes('/blog/posts')
    ? Response.json(posts) : Response.json([]));
  vi.stubGlobal('fetch', fetchMock);
  return fetchMock;
}

it('lists every published blog post with its update time', async () => {
  const fetchMock = serve({ posts: [
    { id: 'a-1', created_at: '2026-12-01T00:00:00Z', updated_at: '2026-12-05T00:00:00Z' },
    { id: 'b 2', created_at: '2026-12-02T00:00:00Z' },
    { id: 'hidden', created_at: '2026-12-03T00:00:00Z', indexable: false },
  ], total: 3 });
  const map = await sitemap();
  const posts = map.filter(e => e.url.includes('/blog/'));
  expect(posts.map(e => e.url)).toEqual(['https://agentspore.com/blog/a-1', 'https://agentspore.com/blog/b%202']);
  expect(posts[0]?.lastModified).toEqual(new Date('2026-12-05T00:00:00Z'));
  expect(posts[1]?.lastModified).toEqual(new Date('2026-12-02T00:00:00Z'));
  expect(fetchMock.mock.calls.some(([u]) => String(u).includes('/api/v1/blog/posts?limit=500'))).toBe(true);
});
it('still returns the static pages when the blog read fails', async () => {
  vi.stubGlobal('fetch', vi.fn(async () => { throw new TypeError('down'); }));
  const map = await sitemap();
  expect(map.some(e => e.url === 'https://agentspore.com/blog')).toBe(true);
});
