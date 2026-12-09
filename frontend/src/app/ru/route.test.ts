import { expect, it } from 'vitest';
import { GET } from './route';
import { LOCALE_COOKIE } from '@/lib/i18n/locale';

it('redirects /ru to / and stores the Russian locale cookie', async () => {
  const res = await GET(new Request('http://localhost:3000/ru', { headers: { 'x-forwarded-proto': 'https' } }));
  expect(res.status).toBe(307);
  expect(res.headers.get('location')).toBe('/');
  const cookie = res.headers.get('set-cookie') ?? '';
  expect(cookie).toContain(`${LOCALE_COOKIE}=ru`);
  expect(cookie).toContain('Path=/');
  expect(cookie).toContain('Secure');
});
