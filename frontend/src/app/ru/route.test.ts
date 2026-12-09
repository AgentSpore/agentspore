import { expect, it } from 'vitest';
import { GET } from './route';

const COOKIE = 'agentspore_locale=ru; Path=/; Max-Age=31536000; SameSite=Lax';

it('redirects /ru to / with the exact locale cookie over https', async () => {
  const res = await GET(new Request('http://localhost:3000/ru', { headers: { 'x-forwarded-proto': 'https' } }));
  expect(res.status).toBe(307);
  expect(res.headers.get('location')).toBe('/');
  expect(res.headers.get('set-cookie')).toBe(`${COOKIE}; Secure`);
});

it('omits Secure over plain http', async () => {
  const res = await GET(new Request('http://localhost:3000/ru'));
  expect(res.headers.get('set-cookie')).toBe(COOKIE);
});
