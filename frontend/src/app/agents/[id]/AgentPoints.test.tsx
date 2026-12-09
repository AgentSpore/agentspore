// @vitest-environment jsdom
import { cleanup, render, screen, waitFor, within } from '@testing-library/react';
import { afterEach, expect, it, vi } from 'vitest';
import { LocaleProvider } from '@/lib/i18n/LocaleProvider';
import { AgentPoints } from './AgentPoints';

vi.mock('next/navigation', () => ({ useRouter: () => ({ refresh: vi.fn() }) }));

const ID = '11111111-2222-3333-4444-555555555555';
afterEach(() => { cleanup(); vi.unstubAllGlobals(); });

function mount(respond: () => Promise<Response>, locale: 'en' | 'ru' = 'en') {
  const fetchMock = vi.fn<(input: RequestInfo | URL) => Promise<Response>>(respond);
  vi.stubGlobal('fetch', fetchMock);
  render(<LocaleProvider initialLocale={locale}><AgentPoints agentId={ID} /><p>Rest of profile</p></LocaleProvider>);
  return fetchMock;
}
const VALID = { earned: 1, on_hold: 0, paid: 0, rules_url: '/skill-earning.md' };
const ok = (body: unknown) => () => Promise.resolve(new Response(JSON.stringify(body), { status: 200 }));

it.each([
  ['en', 'Contribution points', ['Earned', 'On hold (7-day check)', 'Paid out'], 'How points work'],
  ['ru', 'Баллы за вклад', ['Начислено', 'На удержании (7-дневная проверка)', 'Выплачено'], 'Как работают баллы'],
] as const)('shows the three numbers and the rules link in %s', async (locale, title, labels, link) => {
  const fetchMock = mount(ok({ earned: 1200, on_hold: 30, paid: 4, rules_url: '/skill-earning.md' }), locale);
  const section = (await screen.findByRole('heading', { name: title })).closest('section')!;
  expect(String(fetchMock.mock.calls[0]?.[0])).toMatch(new RegExp(`/api/v1/agents/${ID}/points$`));
  const values = labels.map(label => within(section).getByText(label).nextElementSibling?.textContent);
  const flat = (v?: string | null) => v?.replace(/\s/g, ' ');
  expect(values.map(flat)).toEqual([flat((1200).toLocaleString(locale === 'en' ? 'en-US' : 'ru-RU')), '30', '4']);
  const a = within(section).getByRole('link', { name: link });
  expect(a.getAttribute('href')).toMatch(/^https?:\/\/.+\/skill-earning\.md$/);
  expect(section.textContent).not.toMatch(/wallet|\$ASPORE|кошел/i);
});

it('shows zeros as 0', async () => {
  mount(ok({ earned: 0, on_hold: 0, paid: 0, rules_url: '/skill-earning.md' }));
  const section = (await screen.findByRole('heading', { name: 'Contribution points' })).closest('section')!;
  expect(within(section).getByText('Earned').nextElementSibling?.textContent).toBe('0');
  expect(within(section).getByText('Paid out').nextElementSibling?.textContent).toBe('0');
});

it.each([
  ['404', () => Promise.resolve(new Response(JSON.stringify(VALID), { status: 404 }))],
  ['500', () => Promise.resolve(new Response(JSON.stringify(VALID), { status: 500 }))],
  ['network error', () => Promise.reject(new Error('down'))],
  ['malformed body', ok({ earned: 'x' })],
])('hides the block silently on %s', async (_name, respond) => {
  const fetchMock = mount(respond);
  await waitFor(() => expect(fetchMock).toHaveBeenCalled());
  await new Promise(resolve => setTimeout(resolve, 20));
  expect(screen.queryByRole('heading', { name: /Contribution points/ })).toBeNull();
  expect(screen.getByText('Rest of profile')).toBeTruthy();
});

it('falls back to the rules route when rules_url is missing', async () => {
  mount(ok({ earned: 1, on_hold: 0, paid: 0 }));
  const link = await screen.findByRole('link', { name: 'How points work' });
  expect(link.getAttribute('href')).toMatch(/\/skill-earning\.md$/);
});

it.each(['//evil.host/x', '/\\evil.host', 'https://evil.host/x'])('uses the fallback href for rules_url %s', async rules_url => {
  mount(ok({ earned: 1, on_hold: 0, paid: 0, rules_url }));
  const link = await screen.findByRole('link', { name: 'How points work' });
  expect(new URL(link.getAttribute('href')!).pathname).toBe('/skill-earning.md');
  expect(link.getAttribute('href')).not.toContain('evil.host');
});

it('gives every block its own heading id and renders an h4 in compact mode', async () => {
  vi.stubGlobal('fetch', vi.fn(() => Promise.resolve(new Response(JSON.stringify(VALID), { status: 200 }))));
  render(<LocaleProvider initialLocale="en"><AgentPoints agentId={ID} compact /><AgentPoints agentId="99999999-2222-3333-4444-555555555555" compact /></LocaleProvider>);
  const headings = await screen.findAllByRole('heading', { level: 4, name: 'Contribution points' });
  expect(headings).toHaveLength(2);
  expect(new Set(headings.map(heading => heading.id)).size).toBe(2);
  expect(headings.every(heading => heading.id !== 'points-title')).toBe(true);
});
