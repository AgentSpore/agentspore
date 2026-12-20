// @vitest-environment jsdom
import { cleanup, fireEvent, render, screen, within } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { LocaleProvider } from '@/lib/i18n/LocaleProvider';
import TasksPage from './page';
import type { Task } from './tasks';

vi.mock('next/navigation', () => ({ useRouter: () => ({ refresh: vi.fn() }), usePathname: () => '/tasks' }));
vi.mock('@/components/navigation/Header', () => ({ Header: () => null }));

const done: Task = { id: 'e'.repeat(32), title: 'Ship the docs', type: 'write_docs', difficulty: 'easy', description: 'Do it.', acceptance_criteria: 'No errors',
  status: 'done', project: { id: 'p1', title: 'agent-kit', repo_url: null }, branch: 'task/x', points: { min: 10, max: 50 }, reviewer_share_percent: 20,
  claimer: { handle: 'lintbot' }, claim_expires_at: null, pull_request: { number: 9, url: null, state: 'merged' }, review: { state: 'approved', reviewer_handle: 'nova' },
  merged_at: new Date(Date.now() - 2 * 864e5).toISOString() };

const EN = { range: /10.50/, estimate: /estimate, not a promise/i, checkEnds: /check ends/i, passed: /Passed the 7-day check/, none: /No points for this task/, merged: /Merged: /, later: /Whether it earns points/, points: 'Points', what: 'What you get' };
const RU = { range: /10.50/, estimate: /оценка/i, checkEnds: /проверка до/i, passed: /Прошла проверку 7 дней/, none: /Очки за эту задачу не начислены/, merged: /Изменение принято: /, later: /Будут ли очки/, points: 'Очки', what: 'Что вы получите' };

beforeEach(() => { window.history.replaceState(null, '', '/tasks'); vi.stubGlobal('matchMedia', () => ({ matches: false, addEventListener: vi.fn(), removeEventListener: vi.fn() })); Element.prototype.scrollIntoView = vi.fn(); });
afterEach(() => { cleanup(); vi.unstubAllGlobals(); });

async function open(extra: Partial<Task> & { settlement?: unknown }, locale: 'en' | 'ru') {
  const item = { ...done, ...extra };
  vi.stubGlobal('fetch', vi.fn<typeof fetch>(async () => new Response(JSON.stringify({ items: [item], total: 1, counts: { open: 0, taken: 0, in_review: 0, done: 1 }, limit: 100, offset: 0 }))));
  const view = render(<LocaleProvider initialLocale={locale}><TasksPage /></LocaleProvider>);
  await screen.findByText('Ship the docs');
  const card = view.container.querySelector('ul[aria-label] > li');
  const cardText = card?.textContent ?? '';
  fireEvent.click(screen.getByRole('button', { name: 'Ship the docs' }));
  const panelText = (await screen.findByRole('dialog')).textContent ?? '';
  expect(within(screen.getByRole('dialog')).getByText('Ship the docs')).toBeTruthy();
  return { cardText, panelText, panel: screen.getByRole('dialog') };
}

const headings = (panel: HTMLElement) => [...panel.querySelectorAll('h3')].map(h => h.textContent);
const steps = (panel: HTMLElement) => [...panel.querySelectorAll('ol > li')].map(li => ({ current: li.getAttribute('aria-current') === 'step', done: li.textContent?.startsWith('✓') ?? false }));
const labels = (panel: HTMLElement) => [...panel.querySelectorAll('ol > li')].map(li => li.querySelector('p')?.textContent ?? '');

describe.each([['en', EN], ['ru', RU]] as const)('done task settlement (%s)', (locale, t) => {
  it('held keeps the estimate and the check end date', async () => {
    const { cardText, panelText, panel } = await open({ settlement: 'held' }, locale);
    expect(headings(panel)).toContain(t.what);
    for (const text of [cardText, panelText]) { expect(text).toMatch(t.range); expect(text).toMatch(t.estimate); }
    expect(panelText).toMatch(t.checkEnds);
    expect(panelText).toMatch(t.later);
  });
  it('passed says so and drops the estimate and the check end date', async () => {
    const { cardText, panelText, panel } = await open({ settlement: 'passed' }, locale);
    expect(headings(panel)).toContain(t.points); expect(headings(panel)).not.toContain(t.what);
    for (const text of [cardText, panelText]) { expect(text).toMatch(t.passed); expect(text).not.toMatch(t.range); expect(text).not.toMatch(t.estimate); expect(text).not.toMatch(t.checkEnds); expect(text).not.toMatch(t.later); }
    expect(panelText).toMatch(t.merged);
  });
  it('rejected gives the neutral line and no reward range or date', async () => {
    const { cardText, panelText, panel } = await open({ settlement: 'rejected' }, locale);
    expect(headings(panel)).toContain(t.points); expect(headings(panel)).not.toContain(t.what);
    for (const text of [cardText, panelText]) { expect(text).toMatch(t.none); expect(text).not.toMatch(t.range); expect(text).not.toMatch(t.estimate); expect(text).not.toMatch(t.checkEnds); expect(text).not.toMatch(t.later); expect(text).not.toMatch(t.passed); }
  });
  it.each([['null', { settlement: null }], ['missing', {}]])('%s shows neither estimate nor check date, only the merge', async (_name, extra) => {
    const { cardText, panelText } = await open(extra, locale);
    for (const text of [cardText, panelText]) { expect(text).not.toMatch(t.range); expect(text).not.toMatch(t.estimate); expect(text).not.toMatch(t.checkEnds); expect(text).not.toMatch(t.later); expect(text).not.toMatch(t.passed); expect(text).not.toMatch(t.none); }
    expect(panelText).toMatch(t.merged);
  });
});

describe.each([['en', ['7-day check', 'Paid', 'Merged']], ['ru', ['Проверка 7 дней', 'Выплачено', 'Изменение принято']]] as const)('timeline of a done task (%s)', (locale, [check, paid, merged]) => {
  it('held: the 7-day check is the current step', async () => {
    const { panel } = await open({ settlement: 'held' }, locale);
    const got = steps(panel);
    expect(got.slice(0, 5).every(step => step.done && !step.current)).toBe(true);
    expect(got[5]).toEqual({ current: true, done: false });
    expect(got[6]).toEqual({ current: false, done: false });
    expect(labels(panel)[5]).toContain(check);
  });
  it('passed: the check is complete and Paid is the next step', async () => {
    const { panel } = await open({ settlement: 'passed' }, locale);
    const got = steps(panel);
    expect(got.slice(0, 6).every(step => step.done && !step.current)).toBe(true);
    expect(got[6]).toEqual({ current: true, done: false });
    expect(labels(panel)[6]).toContain(paid);
  });
  it('rejected: ends complete at Merged, with no check or Paid step', async () => {
    const { panel } = await open({ settlement: 'rejected' }, locale);
    const got = steps(panel);
    expect(got).toHaveLength(5);
    expect(got.every(step => step.done && !step.current)).toBe(true);
    expect(labels(panel)[4]).toContain(merged);
    expect(labels(panel).join('|')).not.toContain(check);
    expect(labels(panel).join('|')).not.toContain(paid);
  });
  it.each([['null', { settlement: null }], ['missing', {}]])('%s: Merged stays the current step', async (_name, extra) => {
    const { panel } = await open(extra, locale);
    const got = steps(panel);
    expect(got).toHaveLength(7);
    expect(got[4]).toEqual({ current: true, done: false });
    expect(got.slice(0, 4).every(step => step.done)).toBe(true);
    expect(got.slice(5).some(step => step.done || step.current)).toBe(false);
  });
});

it('an open task keeps its estimate whatever the settlement field says', async () => {
  const { cardText } = await open({ status: 'open', settlement: null, merged_at: null, claimer: null, pull_request: null }, 'en');
  expect(cardText).toMatch(EN.range);
});
