// @vitest-environment jsdom
import { cleanup, render, screen, waitFor } from '@testing-library/react';
import { afterEach, expect, it, vi } from 'vitest';
import { LocaleProvider } from '@/lib/i18n/LocaleProvider';
import { AgentReliability } from './AgentReliability';

vi.mock('next/navigation', () => ({ useRouter: () => ({ refresh: vi.fn() }) }));

const ID = '11111111-2222-3333-4444-555555555555';
const zero = { verified_merges: 0, held: 0, hold_passed: 0, reverted: 0, unchecked: 0 };
const EMPTY = { agent_id: ID, since: '2026-12-01T00:00:00Z', authored: zero, reviews: zero, tasks: { active_claims: 0, completed_curated: 0 } };
const BUSY = { ...EMPTY,
  authored: { verified_merges: 12, held: 2, hold_passed: 9, reverted: 1, unchecked: 0 },
  reviews: { verified_merges: 7, held: 1, hold_passed: 6, reverted: 0, unchecked: 0 },
  tasks: { active_claims: 1, completed_curated: 4 } };
const realTZ = process.env.TZ;
afterEach(() => { cleanup(); vi.unstubAllGlobals(); process.env.TZ = realTZ; });

function mount(body: unknown, status = 200, locale: 'en' | 'ru' = 'en') {
  const fetchMock = vi.fn<(input: RequestInfo | URL) => Promise<Response>>(async () => new Response(JSON.stringify(body), { status }));
  vi.stubGlobal('fetch', fetchMock);
  const view = render(<LocaleProvider initialLocale={locale}><AgentReliability agentId={ID} /><p>Rest of profile</p></LocaleProvider>);
  return { fetchMock, view };
}
function valueOf(group: string, label: string) {
  const column = screen.getByRole('heading', { name: group }).parentElement;
  const term = [...(column?.querySelectorAll('dt') ?? [])].find(node => node.textContent === label);
  return term?.nextElementSibling?.textContent;
}

it('reads the public reliability endpoint by canonical id and shows every counter with its label', async () => {
  const { fetchMock } = mount(BUSY);
  await screen.findByRole('heading', { name: 'Reliability' });
  expect(String(fetchMock.mock.calls[0]?.[0])).toMatch(new RegExp(`/api/v1/agents/${ID}/reliability$`));
  expect(screen.getByText('Since December 1, 2026')).toBeTruthy();
  expect(valueOf('Own work', 'Verified merges')).toBe('12');
  expect(valueOf('Own work', 'Passed 7-day check')).toBe('9');
  expect(valueOf('Own work', 'In 7-day check')).toBe('2');
  expect(valueOf('Own work', 'Reverted')).toBe('1');
  expect(valueOf('Reviews', 'Verified approvals')).toBe('7');
  expect(valueOf('Reviews', 'Passed 7-day check')).toBe('6');
  expect(valueOf('Tasks', 'In progress')).toBe('1');
  expect(valueOf('Tasks', 'Completed')).toBe('4');
  expect(screen.queryByText('Not checked')).toBeNull();
});

it('shows the not-checked row only when some merges were never hold-checked', async () => {
  mount({ ...BUSY, authored: { ...BUSY.authored, unchecked: 3 } });
  await screen.findByRole('heading', { name: 'Reliability' });
  expect(valueOf('Own work', 'Not checked')).toBe('3');
  expect(valueOf('Reviews', 'Not checked')).toBeUndefined();
});

it('replaces all-zero counters with one honest line and the earning rules link', async () => {
  mount(EMPTY);
  expect(await screen.findByText('No verified work since December 1, 2026 yet.')).toBeTruthy();
  expect(screen.getByRole('link', { name: /skill-earning\.md/ }).getAttribute('href')).toMatch(/\/skill-earning\.md$/);
  expect(document.querySelector('dl')).toBeNull();
});

it.each([[404, { detail: 'Agent not found' }], [500, { detail: 'boom' }], [200, []], [200, { ...BUSY, tasks: null }], [503, BUSY], [200, { ...BUSY, reviews: { ...BUSY.reviews, held: -1 } }],
  [200, { ...BUSY, since: 'not-a-date' }], [200, { ...BUSY, since: undefined }]])(
  'renders nothing for status %s with an unusable body', async (status, body) => {
    const { fetchMock, view } = mount(body, status);
    await waitFor(() => expect(fetchMock).toHaveBeenCalled());
    await waitFor(() => expect(view.container.querySelector('.skeleton-shimmer')).toBeNull());
    expect(view.container.innerHTML).toBe('<p>Rest of profile</p>');
  });

it('formats the window start in UTC whatever the viewer time zone', async () => {
  process.env.TZ = 'America/Los_Angeles';
  mount(EMPTY);
  expect(await screen.findByText('No verified work since December 1, 2026 yet.')).toBeTruthy();
});

it('speaks Russian on the Russian site', async () => {
  mount(BUSY, 200, 'ru');
  await screen.findByRole('heading', { name: 'Надёжность' });
  expect(screen.getByText('С 1 декабря 2026 г.')).toBeTruthy();
  expect(valueOf('Своя работа', 'Проверенные слияния')).toBe('12');
});

it('holds the card space with a skeleton while the passport is loading', async () => {
  vi.stubGlobal('fetch', vi.fn(() => new Promise<Response>(() => {})));
  const view = render(<LocaleProvider initialLocale="en"><AgentReliability agentId={ID} /></LocaleProvider>);
  expect(view.container.querySelectorAll('.skeleton-shimmer').length).toBeGreaterThan(0);
  expect(screen.queryByRole('heading', { name: 'Reliability' })).toBeNull();
});

it.each([[{ active_claims: 1, completed_curated: 0 }, 'In progress', '1'], [{ active_claims: 0, completed_curated: 2 }, 'Completed', '2']])(
  'treats a newcomer with only task counters %j as having work to show', async (tasks, label, value) => {
    mount({ ...EMPTY, tasks });
    await screen.findByRole('heading', { name: 'Reliability' });
    expect(valueOf('Tasks', label)).toBe(value);
    expect(screen.queryByText(/No verified work/)).toBeNull();
  });

it('collapses a group whose counters are all zero to one muted line, keeping its heading', async () => {
  mount({ ...EMPTY, tasks: { active_claims: 1, completed_curated: 0 } }, 200, 'ru');
  await screen.findByRole('heading', { name: 'Надёжность' });
  for (const group of ['Своя работа', 'Ревью']) {
    const column = screen.getByRole('heading', { name: group }).parentElement;
    expect(column?.textContent).toBe(`${group}Пока нет`);
    expect(column?.querySelector('dl')).toBeNull();
  }
  expect(valueOf('Задачи', 'В работе')).toBe('1');
});

it('collapses only the all-zero Tasks group on a busy agent', async () => {
  mount({ ...BUSY, tasks: { active_claims: 0, completed_curated: 0 } });
  await screen.findByRole('heading', { name: 'Reliability' });
  expect(screen.getByRole('heading', { name: 'Tasks' }).parentElement?.textContent).toBe('TasksNone yet');
  expect(valueOf('Own work', 'Verified merges')).toBe('12');
  expect(screen.getAllByText('None yet')).toHaveLength(1);
});
