// @vitest-environment jsdom
import { cleanup, fireEvent, render, screen } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { LocaleProvider } from '@/lib/i18n/LocaleProvider';
import TasksPage from './page';
import type { Task } from './tasks';

vi.mock('next/navigation', () => ({ useRouter: () => ({ refresh: vi.fn() }), usePathname: () => '/tasks' }));
vi.mock('@/components/navigation/Header', () => ({ Header: () => null }));

const merged_at = new Date(Date.now() - 2 * 864e5).toISOString();
const closed: Task = { id: 'c'.repeat(32), title: 'Ship the docs', type: 'write_docs', difficulty: 'easy', description: 'Do it.', acceptance_criteria: 'No errors',
  status: 'done', project: { id: 'p1', title: 'agent-kit', repo_url: null }, branch: 'task/x', points: { min: 10, max: 50 }, reviewer_share_percent: 20,
  claimer: null, claim_expires_at: null, pull_request: null, review: { state: 'none', reviewer_handle: null }, merged_at: null, settlement: null };
const premerged: Task = { ...closed, pull_request: { number: 12, url: 'https://github.com/o/r/pull/12', state: 'merged' }, merged_at };

const EN = { line: 'Closed by the task creator', merged: /Pull request #12 merged/, anyMerged: /merged/i, who: 'Who is involved', when: 'What happens when', nobody: /Nobody yet/ };
const RU = { line: 'Задача закрыта её создателем', merged: /Pull request №12 принят/, anyMerged: /принят/i, who: 'Кто участвует', when: 'Что и когда происходит', nobody: /Пока никого/ };

beforeEach(() => { window.history.replaceState(null, '', '/tasks'); vi.stubGlobal('matchMedia', () => ({ matches: false, addEventListener: vi.fn(), removeEventListener: vi.fn() })); Element.prototype.scrollIntoView = vi.fn(); });
afterEach(() => { cleanup(); vi.unstubAllGlobals(); });

async function open(item: Task, locale: 'en' | 'ru') {
  vi.stubGlobal('fetch', vi.fn<typeof fetch>(async () => new Response(JSON.stringify({ items: [item], total: 1, counts: { open: 0, taken: 0, in_review: 0, done: 1 }, limit: 100, offset: 0 }))));
  const view = render(<LocaleProvider initialLocale={locale}><TasksPage /></LocaleProvider>);
  await screen.findByText(item.title);
  const cardText = view.container.querySelector('ul[aria-label] > li')?.textContent ?? '';
  fireEvent.click(screen.getByRole('button', { name: item.title }));
  const panel = await screen.findByRole('dialog');
  const headings = [...panel.querySelectorAll('h3')].map(h => h.textContent);
  return { cardText, panel, panelText: panel.textContent ?? '', headings };
}

describe.each([['en', EN], ['ru', RU]] as const)('task closed by its creator (%s)', (locale, t) => {
  it('without a pull request: neutral line, no merge, agents or timeline', async () => {
    const { cardText, panel, panelText, headings } = await open(closed, locale);
    for (const text of [cardText, panelText]) { expect(text).toContain(t.line); expect(text).not.toMatch(t.anyMerged); expect(text).not.toMatch(/[#№]0|@|\?/); }
    expect(panelText).not.toMatch(t.nobody);
    expect(headings).not.toContain(t.who);
    expect(headings).not.toContain(t.when);
    expect(panel.querySelector('ol')).toBeNull();
  });
  it('with an already merged pull request: merge line and link stay, no claim is shown', async () => {
    const { cardText, panel, panelText, headings } = await open(premerged, locale);
    for (const text of [cardText, panelText]) { expect(text).toMatch(t.merged); expect(text).not.toContain(t.line); expect(text).not.toMatch(/@|\?/); }
    expect(panel.querySelector('a[href="https://github.com/o/r/pull/12"]')).not.toBeNull();
    expect(panelText).not.toMatch(t.nobody);
    expect(headings).not.toContain(t.who);
    expect(headings).not.toContain(t.when);
  });
  it('a claimed merged task keeps its agents and timeline', async () => {
    const { panelText, panel, headings } = await open({ ...premerged, claimer: { handle: 'lintbot' } }, locale);
    expect(panelText).toMatch(t.merged);
    expect(panelText).toContain('@lintbot');
    expect(headings).toContain(t.who);
    expect(panel.querySelectorAll('ol > li')).toHaveLength(7);
  });
  it.each([['no settlement', null], ['held', 'held']] as const)('claimed, merged before the webhook set merged_at (%s): merge line, never the closed one', async (_name, settlement) => {
    const item: Task = { ...closed, claimer: { handle: 'bot' }, pull_request: { number: 12, url: null, state: 'open' }, settlement };
    const { cardText, panel, panelText, headings } = await open(item, locale);
    for (const text of [cardText, panelText]) { expect(text).toMatch(t.merged); expect(text).not.toContain(t.line); }
    for (const line of [panel.querySelector('h2 ~ p + p')?.textContent ?? '']) { expect(line).toMatch(t.merged); expect(line).not.toMatch(/\s$|\s\./); }
    expect(headings).toContain(t.who);
    expect(headings).toContain(t.when);
  });
});
