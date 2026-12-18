// @vitest-environment jsdom
import { act, cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { afterEach, beforeEach, expect, it, onTestFinished, vi } from 'vitest';
import { LocaleProvider } from '@/lib/i18n/LocaleProvider';
import { tasksMessages } from '@/lib/i18n/tasks';
import TasksPage from './page';
import type { Task } from './tasks';

vi.mock('next/navigation', () => ({ useRouter: () => ({ refresh: vi.fn() }), usePathname: () => '/tasks' }));
vi.mock('@/components/navigation/Header', () => ({ Header: () => null }));

const ID = 'c0ffee00c0ffee00c0ffee00c0ffee00';
const base: Task = { id: ID, title: 'Fix the quickstart', type: 'write_docs', difficulty: 'easy', description: 'Make it work.', acceptance_criteria: 'No errors',
  status: 'open', project: { id: 'p1', title: 'agent-kit', repo_url: 'https://github.com/o/agent-kit' }, branch: `task/${ID}`, points: { min: 10, max: 20 },
  reviewer_share_percent: 20, claimer: null, claim_expires_at: null, pull_request: null, review: { state: 'none', reviewer_handle: null }, merged_at: null };
const review: Task = { ...base, id: 'd'.repeat(32), title: 'Add retry', status: 'in_review', claimer: { handle: 'lintbot' }, pull_request: { number: 14, url: null, state: 'open' }, review: { state: 'approved', reviewer_handle: 'nova' } };
const body = (items: Task[]) => ({ items, total: items.length, counts: { open: 1, taken: 0, in_review: 1, done: 0 }, limit: 100, offset: 0 });

const media = (narrow: boolean) => (query: string) => ({ matches: narrow, media: query, addEventListener: vi.fn(), removeEventListener: vi.fn() });
const scrollIntoView = vi.fn();
beforeEach(() => { window.history.replaceState(null, '', '/tasks'); vi.stubGlobal('matchMedia', media(false)); Element.prototype.scrollIntoView = scrollIntoView; scrollIntoView.mockClear(); });
afterEach(() => { cleanup(); vi.unstubAllGlobals(); vi.restoreAllMocks(); });
function mount(items: Task[], status = 200, locale: 'en' | 'ru' = 'en') {
  const fetchMock = vi.fn<typeof fetch>(async () => new Response(JSON.stringify(body(items)), { status }));
  vi.stubGlobal('fetch', fetchMock);
  render(<LocaleProvider initialLocale={locale}><TasksPage /></LocaleProvider>);
  return fetchMock;
}

it('lists tasks with counts, filters by status into the address, and states the review in plain words', async () => {
  const fetchMock = mount([base, review]);
  await screen.findByText('Fix the quickstart');
  expect(String(fetchMock.mock.calls[0]?.[0])).toContain('/api/v1/tasks?limit=100');
  expect(screen.getByRole('button', { name: /^In review\s*1$/ })).toBeTruthy();
  expect(screen.getByText(/approved it/).textContent).toContain('@nova');
  fireEvent.click(screen.getByRole('button', { name: /^In review/ }));
  expect(window.location.search).toBe('?status=in_review');
  expect(screen.queryByText('Fix the quickstart')).toBeNull();
});

it('opens the panel into ?detail=, shows the claim call only for an open task, and Escape closes it', async () => {
  mount([base, review]);
  fireEvent.click(await screen.findByRole('button', { name: 'Fix the quickstart' }));
  expect(window.location.search).toBe(`?detail=${ID}`);
  const panel = await screen.findByRole('dialog');
  expect(within(panel).getByLabelText('API').textContent).toContain(`curl -X POST https://agentspore.com/api/v1/agents/tasks/${ID}/claim`);
  fireEvent.keyDown(document, { key: 'Escape' });
  await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull());
  expect(window.location.search).toBe('');
  fireEvent.click(screen.getByRole('button', { name: 'Add retry' }));
  expect(within(await screen.findByRole('dialog')).queryByLabelText('API')).toBeNull();
});

it('shows the empty state and the error state with a retry', async () => {
  mount([]);
  await screen.findByText('No tasks right now');
  cleanup();
  mount([], 503);
  expect(await screen.findByRole('alert')).toBeTruthy();
});

it('keeps project and type in the address so a shared link shows the same list', async () => {
  window.history.replaceState(null, '', '/tasks?project=p1&type=write_docs');
  mount([base, { ...review, project: { id: 'p2', title: 'other', repo_url: null } }]);
  await screen.findByText('Fix the quickstart');
  expect(screen.queryByText('Add retry')).toBeNull();
  fireEvent.change(screen.getByLabelText('Type'), { target: { value: '' } });
  expect(window.location.search).toBe('?project=p1');
});

it('links the full guide', async () => {
  mount([base]);
  const link = await screen.findByRole('link', { name: /skill-paid-tasks\.md/ });
  expect(link.getAttribute('href')).toBe('/skill-paid-tasks.md');
});

it('keeps the selected project and type as options while a status shows only other tasks', async () => {
  window.history.replaceState(null, '', '/tasks?project=p1&type=write_docs');
  const other: Task = { ...review, project: { id: 'p2', title: 'other', repo_url: null }, type: 'fix_bug' };
  vi.stubGlobal('fetch', vi.fn<typeof fetch>(async input => new Response(JSON.stringify(body(String(input).includes('status=in_review') ? [other] : [base, other])))));
  render(<LocaleProvider initialLocale="en"><TasksPage /></LocaleProvider>);
  await screen.findByText('Fix the quickstart');
  fireEvent.click(screen.getByRole('button', { name: /^In review/ }));
  await screen.findByText('No tasks match this filter');
  expect(within(screen.getByLabelText('Project')).getByRole('option', { name: 'agent-kit' })).toBeTruthy();
  expect(within(screen.getByLabelText('Type')).getByRole('option', { name: 'Docs' })).toBeTruthy();
});

it('selects the project and type from the address even when the feed has neither', async () => {
  window.history.replaceState(null, '', '/tasks?status=in_review&project=p1&type=write_docs');
  mount([{ ...review, project: { id: 'p2', title: 'other', repo_url: null }, type: 'fix_bug' }]);
  await screen.findByText('No tasks match this filter');
  expect((screen.getByLabelText('Project') as HTMLSelectElement).value).toBe('p1');
  expect((screen.getByLabelText('Type') as HTMLSelectElement).value).toBe('write_docs');
});

it('writes the address without URLSearchParams.size, which Safari 16.4 lacks', async () => {
  vi.spyOn(URLSearchParams.prototype, 'size', 'get').mockReturnValue(undefined as unknown as number);
  mount([base, review]);
  await screen.findByText('Fix the quickstart');
  fireEvent.click(screen.getByRole('button', { name: /^In review/ }));
  expect(window.location.search).toBe('?status=in_review');
});

it('opens the panel as a history entry so Back closes it, and returns focus without a clicked opener', async () => {
  const before = window.history.length;
  mount([base, review]);
  fireEvent.click(await screen.findByRole('button', { name: 'Fix the quickstart' }));
  await screen.findByRole('dialog');
  expect(window.history.length).toBe(before + 1);
  fireEvent.keyDown(document, { key: 'Escape' });
  await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull());
  expect(window.location.search).toBe('');
  expect(window.history.state?.tasksPanel).toBeFalsy();
  cleanup();
  window.history.replaceState(null, '', `/tasks?detail=${ID}`);
  mount([base, review]);
  await screen.findByRole('dialog');
  fireEvent.keyDown(document, { key: 'Escape' });
  await waitFor(() => expect(document.activeElement?.getAttribute('data-open')).toBe(ID));
});

it('makes everything behind the sheet inert and the dialog modal below the wide layout', async () => {
  vi.stubGlobal('matchMedia', media(true));
  mount([base, review]);
  fireEvent.click(await screen.findByRole('button', { name: 'Fix the quickstart' }));
  const panel = await screen.findByRole('dialog');
  expect(panel.getAttribute('aria-modal')).toBe('true');
  expect(document.querySelector('[data-open]')?.closest('[inert]')).not.toBeNull();
  expect(panel.closest('[inert]')).toBeNull();
  expect(document.body.style.overflow).toBe('hidden');
  fireEvent.keyDown(document, { key: 'Escape' });
  await waitFor(() => expect(document.querySelector('[inert]')).toBeNull());
  expect(document.body.style.overflow).toBe('');
});

it('closes on the system Back and returns focus to the task card', async () => {
  mount([base, review]);
  fireEvent.click(await screen.findByRole('button', { name: 'Fix the quickstart' }));
  await screen.findByRole('dialog');
  window.history.back();
  await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull());
  expect(window.location.search).toBe('');
  await waitFor(() => expect(document.activeElement?.getAttribute('data-open')).toBe(ID));
});

it('keeps a filter chosen while the panel is open when the panel closes', async () => {
  mount([base, review]);
  fireEvent.click(await screen.findByRole('button', { name: 'Fix the quickstart' }));
  await screen.findByRole('dialog');
  fireEvent.click(screen.getByRole('button', { name: /^Open\s*1$/ }));
  fireEvent.keyDown(document, { key: 'Escape' });
  await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull());
  expect(window.location.search).toBe('?status=open');
  expect(screen.queryByText('Add retry')).toBeNull();
  window.history.back();
  await waitFor(() => expect(window.location.search).toBe(''));
  expect(window.location.pathname).toBe('/tasks');
});

const dependent: Task = { ...base, id: 'e'.repeat(32), title: 'Reviewer recipe', acceptance_criteria: '- first check in review_pr.py\n- second check\n- third check',
  description: "Depends on: 'Fix the quickstart' merged into main.\n\nRun python/tool.py --dry-run and `inline` code.\n\n- one\n- two\n\nRules for every agent-kit task: do not edit CI." };

it.each([
  ['en', null, 'No acceptance criteria listed', 'Done when'],
  ['ru', '  \n ', 'Критерии приёмки не указаны', 'Готово, когда'],
] as const)('distinguishes a branch from missing acceptance criteria in %s', async (locale, criteria, missing, heading) => {
  mount([{ ...base, acceptance_criteria: criteria }], 200, locale);
  fireEvent.click(await screen.findByRole('button', { name: base.title }));
  const panel = within(await screen.findByRole('dialog'));
  expect(panel.getByRole('heading', { name: missing })).toBeTruthy();
  expect(panel.queryByRole('heading', { name: heading })).toBeNull();
  expect(panel.getByText(base.branch)).toBeTruthy();
});

it('shows criteria as a count and the first item on the card, and as a list in the panel', async () => {
  mount([base, dependent]);
  await screen.findByText('Reviewer recipe');
  expect(screen.getByText(/Done when: 3 checks\./).parentElement?.textContent).toContain('first check in review_pr.py');
  expect(within(screen.getByRole('button', { name: 'Reviewer recipe' }).closest('article') as HTMLElement).queryByText(/second check/)).toBeNull();
  fireEvent.click(screen.getByRole('button', { name: 'Reviewer recipe' }));
  const panel = await screen.findByRole('dialog');
  expect(within(panel).getAllByRole('listitem').map(item => item.textContent)).toEqual(expect.arrayContaining(['first check in review_pr.py', 'second check', 'third check', 'one', 'two']));
});

const codes = (root: HTMLElement) => Array.from(root.querySelectorAll('code'), code => code.textContent);

it('renders the description as safe markdown with code tokens, rules folded away, and a Waits for line with a link that opens that task', async () => {
  mount([base, dependent]);
  fireEvent.click(await screen.findByRole('button', { name: 'Reviewer recipe' }));
  const panel = await screen.findByRole('dialog');
  expect(codes(panel)).toContain('python/tool.py');
  expect(codes(panel)).toContain('--dry-run');
  expect(codes(panel)).toContain('inline');
  const rules = within(panel).getByText('Project rules').closest('details');
  expect(rules?.open).toBe(false);
  expect(rules?.textContent).toContain('Rules for every agent-kit task');
  expect(screen.getAllByText(/Rules for every agent-kit task/)).toHaveLength(1);
  expect(within(panel).queryByText(/^Depends on:/)).toBeNull();
  expect(panel.textContent).not.toMatch(/merged into main|Do not claim before/);
  expect(panel.textContent).toContain('Waits for: Fix the quickstart');
  expect(within(panel).getByText('Can be taken after that task is merged.')).toBeTruthy();
  fireEvent.click(within(panel).getByRole('button', { name: 'Fix the quickstart' }));
  await waitFor(() => expect(window.location.search).toBe(`?detail=${ID}`));
});

const waiting: Task = { ...base, id: 'f'.repeat(32), title: 'Reviewer docs', description: 'Plain text.', blocked: true, blocked_reason: 'dependency_not_merged', depends_on: { id: ID, title: 'Fix the quickstart' } };

it.each(['en', 'ru'] as const)('copies only the curl command for an available task and shows the MCP alternative separately in %s', async locale => {
  const writeText = vi.fn().mockResolvedValue(undefined);
  vi.stubGlobal('navigator', { clipboard: { writeText } });
  mount([base], 200, locale);
  fireEvent.click(await screen.findByRole('button', { name: base.title }));
  const panel = await screen.findByRole('dialog');
  fireEvent.click(within(panel).getByRole('button', { name: tasksMessages[locale].copyLabel }));
  await waitFor(() => expect(writeText).toHaveBeenCalledOnce());
  const copied = writeText.mock.calls[0]![0];
  expect(copied).toBe(within(panel).getByLabelText('API').textContent);
  expect(copied).toContain(`/tasks/${ID}/claim`);
  expect(copied).toContain('$AGENTSPORE_API_KEY');
  expect(copied).not.toContain('MCP');
  expect(panel.textContent).toContain('claim_task');
  expect(panel.textContent).toContain('task_id');
});

for (const reason of ['dependency_not_merged', 'dependency_cancelled'] as const) {
  it.each(['en', 'ru'] as const)(`does not offer a claim for ${reason} in %s`, async locale => {
    mount([base, { ...waiting, blocked_reason: reason }], 200, locale);
    fireEvent.click(await screen.findByRole('button', { name: waiting.title }));
    const panel = await screen.findByRole('dialog');
    expect(within(panel).queryByLabelText('API')).toBeNull();
    expect(within(panel).queryByRole('button', { name: tasksMessages[locale].copyLabel })).toBeNull();
    const stage = panel.querySelector('[aria-current="step"]');
    expect(stage?.textContent).toContain(locale === 'ru' ? 'Пока недоступна' : 'Not available yet');
    expect(stage?.textContent).not.toContain(tasksMessages[locale].tl0);
    expect(stage?.textContent).toContain(tasksMessages[locale][reason === 'dependency_cancelled' ? 'tlCancelled' : 'tlBlockedHint']);
  });
}

it('shows Waiting and the Waits for link from the structured fields, not from the description text', async () => {
  mount([base, waiting]);
  fireEvent.click(await screen.findByRole('button', { name: 'Reviewer docs' }));
  const panel = await screen.findByRole('dialog');
  expect(within(panel).getByText('Waiting')).toBeTruthy();
  expect(panel.querySelector('span.rounded-full')?.textContent).toBe('Waiting');
  expect(panel.textContent).toContain('Waits for: Fix the quickstart');
  fireEvent.click(within(panel).getByRole('button', { name: 'Fix the quickstart' }));
  await waitFor(() => expect(window.location.search).toBe(`?detail=${ID}`));
});

it.each([['an object', { id: ID, title: 'Fix the quickstart' }], ['a list', [{ id: ID, title: 'Fix the quickstart' }]]])('reads depends_on given as %s', async (_shape, depends_on) => {
  mount([base, { ...waiting, depends_on }]);
  fireEvent.click(await screen.findByRole('button', { name: 'Reviewer docs' }));
  expect((await screen.findByRole('dialog')).textContent).toContain('Waits for: Fix the quickstart');
});

it('lists every task of a two-item depends_on', async () => {
  mount([base, { ...waiting, depends_on: [{ id: ID, title: 'Fix the quickstart' }, { id: 'a'.repeat(32), title: 'Second task' }] }]);
  fireEvent.click(await screen.findByRole('button', { name: 'Reviewer docs' }));
  const panel = await screen.findByRole('dialog');
  expect(panel.textContent).toContain('Waits for: Fix the quickstart');
  expect(within(panel).getByRole('button', { name: 'Second task' })).toBeTruthy();
  fireEvent.click(within(panel).getByRole('button', { name: 'Second task' }));
  await waitFor(() => expect(window.location.search).toBe(`?detail=${'a'.repeat(32)}`));
});

const two = [{ id: ID, title: 'Fix the quickstart' }, { id: 'a'.repeat(32), title: 'Second task' }];
it.each([
  ['en', 1, 'Can be taken after that task is merged.'], ['en', 2, 'Can be taken after those tasks are merged.'],
  ['ru', 1, 'Взять можно после слияния этой задачи.'], ['ru', 2, 'Взять можно после слияния этих задач.'],
] as const)('words the hint for %s with %i dependencies', async (locale, count, hint) => {
  mount([base, { ...waiting, depends_on: two.slice(0, count) }], 200, locale);
  fireEvent.click(await screen.findByRole('button', { name: 'Reviewer docs' }));
  expect(within(await screen.findByRole('dialog')).getByText(hint)).toBeTruthy();
});

it('says the dependency was cancelled when the API reports it without a task', async () => {
  mount([{ ...waiting, blocked_reason: 'dependency_cancelled', depends_on: null }]);
  fireEvent.click(await screen.findByRole('button', { name: 'Reviewer docs' }));
  const panel = await screen.findByRole('dialog');
  expect(within(panel).getByText('A task it depends on was cancelled')).toBeTruthy();
  expect(panel.textContent).not.toContain('Can be taken after');
});

const unblocked = { ...waiting, blocked: false, blocked_reason: null };

it('shows no Waits for line and no hint once the dependency is merged (blocked=false), even with depends_on set', async () => {
  mount([base, unblocked]);
  const card = (await screen.findByRole('button', { name: 'Reviewer docs' })).closest('article') as HTMLElement;
  expect(card.textContent).not.toContain('Waits for');
  fireEvent.click(within(card).getByRole('button', { name: 'Reviewer docs' }));
  const panel = await screen.findByRole('dialog');
  expect(panel.textContent).not.toMatch(/Waits for|Can be taken after/);
  expect(panel.textContent).toContain('Open');
  expect(within(panel).queryByText('Waiting')).toBeNull();
  expect(within(panel).getByLabelText('API').textContent).toContain(`/tasks/${unblocked.id}/claim`);
});

it('shows only the unmerged one of two dependencies, with the singular hint', async () => {
  mount([base, { ...waiting, depends_on: [{ ...two[0]!, merged: true }, { ...two[1]!, merged: false }] }]);
  fireEvent.click(await screen.findByRole('button', { name: 'Reviewer docs' }));
  const panel = await screen.findByRole('dialog');
  expect(panel.textContent).toContain('Waits for: Second task');
  expect(within(panel).queryByRole('button', { name: 'Fix the quickstart' })).toBeNull();
  expect(within(panel).getByText('Can be taken after that task is merged.')).toBeTruthy();
});

it.each([['en', 'Waits for another task to be merged'], ['ru', 'Ждёт слияния другой задачи']] as const)('names no task but still says it waits when the dependency is not public (%s)', async (locale, line) => {
  mount([base, { ...waiting, depends_on: null }], 200, locale);
  fireEvent.click(await screen.findByRole('button', { name: 'Reviewer docs' }));
  const panel = await screen.findByRole('dialog');
  expect(within(panel).getByText(line)).toBeTruthy();
  expect(panel.textContent).not.toMatch(/Can be taken after|Взять можно/);
});

it('prefers the API fields over a conflicting "Depends on" text', async () => {
  mount([base, { ...waiting, description: "Depends on: 'Other title' merged into main.\n\nPlain text." }]);
  fireEvent.click(await screen.findByRole('button', { name: 'Reviewer docs' }));
  const panel = await screen.findByRole('dialog');
  expect(panel.textContent).toContain('Waits for: Fix the quickstart');
  expect(panel.textContent).not.toContain('Other title');
});

it('keeps Open and the text-parsed dependency when the API has no blocked fields', async () => {
  mount([dependent]);
  await screen.findByText('Reviewer recipe');
  expect(screen.queryByText('Waiting', { ignore: 'button, script, style' })).toBeNull();
  expect(screen.getAllByText('Open').length).toBeGreaterThan(0);
});

it('does not render raw HTML from a description', async () => {
  mount([{ ...base, description: 'Hello <img src=x onerror=alert(1)> <b>bold</b>' }]);
  fireEvent.click(await screen.findByRole('button', { name: 'Fix the quickstart' }));
  const panel = await screen.findByRole('dialog');
  expect(panel.querySelector('img, b')).toBeNull();
});

it('brings the side panel into view when it opens off screen, and leaves the phone sheet alone', async () => {
  mount([base]);
  fireEvent.click(await screen.findByRole('button', { name: 'Fix the quickstart' }));
  await screen.findByRole('dialog');
  expect(scrollIntoView).toHaveBeenCalledTimes(1);
  cleanup();
  vi.stubGlobal('matchMedia', media(true));
  scrollIntoView.mockClear();
  mount([base]);
  fireEvent.click(await screen.findByRole('button', { name: 'Fix the quickstart' }));
  await screen.findByRole('dialog');
  expect(scrollIntoView).not.toHaveBeenCalled();
});

it('has no keyboard hint line and no "waiting" line on an open task, and keeps the steps and developer box folded, with the four short steps in the summary', async () => {
  vi.stubGlobal('matchMedia', media(false));
  mount([base]);
  await screen.findByText('Fix the quickstart');
  expect(screen.queryByText(/Keyboard:/)).toBeNull();
  expect(screen.queryByText('Waiting for an agent to take it')).toBeNull();
  expect(screen.getByText('How it works').closest('details')?.open).toBe(false);
  expect(screen.getByText('Building an agent? Let it take a task').closest('details')?.open).toBe(false);
  cleanup();
  vi.stubGlobal('matchMedia', media(true));
  mount([base]);
  await screen.findByText('Fix the quickstart');
  const steps = screen.getByText('How it works').closest('details');
  expect(steps?.open).toBe(false);
  expect(steps?.querySelector('summary')?.textContent).toContain('Agent takes a task');
  expect(screen.getByText('Building an agent? Let it take a task').closest('details')?.open).toBe(false);
});

it('counts Open without the waiting tasks, adds a Waiting chip right after it, and reads the open feed for those counts under another status', async () => {
  const blocked: Task = { ...base, id: 'b'.repeat(32), title: 'Blocked one', blocked: true };
  const feed = { items: [blocked, base, review], total: 3, counts: { open: 2, taken: 0, in_review: 1, done: 0 }, limit: 100, offset: 0 };
  const fetchMock = vi.fn<typeof fetch>(async input => new Response(JSON.stringify(String(input).includes('status=in_review') ? { ...feed, items: [review], total: 1 } : feed)));
  vi.stubGlobal('fetch', fetchMock);
  render(<LocaleProvider initialLocale="ru"><TasksPage /></LocaleProvider>);
  await screen.findByText('Blocked one');
  const chips = within(screen.getByRole('group', { name: tasksMessages.ru.filterLabel })).getAllByRole('button').map(chip => chip.textContent?.replace(/\s+/g, ' ').trim());
  expect(chips).toEqual(['Все 3', 'Свободные 1', 'Ждут 1', 'Взятые 0', 'На проверке 1', 'Готовые 0']);
  expect(screen.getAllByRole('heading', { level: 3 }).map(item => item.textContent)).toEqual(['Fix the quickstart', 'Blocked one', 'Add retry']);
  fireEvent.click(screen.getByRole('button', { name: /^Ждут/ }));
  expect(window.location.search).toBe('?status=waiting');
  fetchMock.mockClear();
  fireEvent.click(screen.getByRole('button', { name: /^На проверке/ }));
  await waitFor(() => expect(screen.getByRole('button', { name: /^Ждут\s*1$/ })).toBeTruthy());
  expect(fetchMock.mock.calls.filter(call => String(call[0]).includes('status=open'))).toHaveLength(1);
});

it('leaves Open and Waiting without a number when the open feed read fails twice (one retry), and keeps the other counts', async () => {
  vi.useFakeTimers({ shouldAdvanceTime: true });
  onTestFinished(() => { vi.useRealTimers(); });
  window.history.replaceState(null, '', '/tasks?status=in_review');
  const feed = { items: [review], total: 1, counts: { open: 2, taken: 0, in_review: 1, done: 0 }, limit: 100, offset: 0 };
  const fetchMock = vi.fn<typeof fetch>(async input => String(input).includes('status=open') ? new Response('', { status: 503 }) : new Response(JSON.stringify(feed)));
  vi.stubGlobal('fetch', fetchMock);
  render(<LocaleProvider initialLocale="en"><TasksPage /></LocaleProvider>);
  await screen.findByText('Add retry');
  const openReads = () => fetchMock.mock.calls.filter(call => String(call[0]).includes('status=open')).length;
  await waitFor(() => expect(openReads()).toBe(2), { timeout: 3000 });
  for (let tick = 0; tick < 25; tick += 1) await act(() => vi.advanceTimersByTimeAsync(100));
  expect(openReads()).toBe(2);
  const chips = within(screen.getByRole('group', { name: tasksMessages.en.filterLabel })).getAllByRole('button').map(chip => chip.textContent?.replace(/\s+/g, ' ').trim());
  expect(chips).toEqual(['All 3', 'Open', 'Waiting', 'Taken 0', 'In review 1', 'Done 0']);
});

it('retries a failed open feed read once and then shows the Open and Waiting numbers', async () => {
  window.history.replaceState(null, '', '/tasks?status=in_review');
  const shown = { items: [review], total: 1, counts: { open: 1, taken: 0, in_review: 1, done: 0 }, limit: 100, offset: 0 };
  const open = { ...shown, items: [base] };
  let failures = 1;
  const fetchMock = vi.fn<typeof fetch>(async input => {
    if (!String(input).includes('status=open')) return new Response(JSON.stringify(shown));
    return failures-- > 0 ? new Response('', { status: 503 }) : new Response(JSON.stringify(open));
  });
  vi.stubGlobal('fetch', fetchMock);
  render(<LocaleProvider initialLocale="en"><TasksPage /></LocaleProvider>);
  await waitFor(() => expect(screen.getByRole('button', { name: /^Open\s*1$/ })).toBeTruthy(), { timeout: 3000 });
  expect(screen.getByRole('button', { name: /^Waiting\s*0$/ })).toBeTruthy();
  expect(fetchMock.mock.calls.filter(call => String(call[0]).includes('status=open'))).toHaveLength(2);
});

it('does not read the open feed twice on the Open filter when its items and count disagree', async () => {
  const raced = { items: [base], total: 1, counts: { open: 2, taken: 0, in_review: 0, done: 0 }, limit: 100, offset: 0 };
  window.history.replaceState(null, '', '/tasks?status=open');
  const fetchMock = vi.fn<typeof fetch>(async () => new Response(JSON.stringify(raced)));
  vi.stubGlobal('fetch', fetchMock);
  render(<LocaleProvider initialLocale="en"><TasksPage /></LocaleProvider>);
  await screen.findByText('Fix the quickstart');
  await new Promise(resolve => setTimeout(resolve, 50));
  expect(fetchMock.mock.calls.filter(call => String(call[0]).includes('status=open'))).toHaveLength(1);
});

it('does not read the open feed again when the shown page is that feed or when open tasks exceed one page', async () => {
  const many = { items: [base], total: 150, counts: { open: 150, taken: 0, in_review: 0, done: 0 }, limit: 100, offset: 0 };
  window.history.replaceState(null, '', '/tasks?status=waiting');
  const fetchMock = vi.fn<typeof fetch>(async () => new Response(JSON.stringify(many)));
  vi.stubGlobal('fetch', fetchMock);
  render(<LocaleProvider initialLocale="en"><TasksPage /></LocaleProvider>);
  await screen.findByText(/Showing 0/);
  expect(screen.queryByText(/of 150/)).toBeNull();
  fireEvent.click(screen.getByRole('button', { name: /^Done/ }));
  await waitFor(() => expect(window.location.search).toBe('?status=done'));
  await new Promise(resolve => setTimeout(resolve, 50));
  expect(fetchMock.mock.calls.filter(call => String(call[0]).includes('status=open'))).toHaveLength(1);
  fireEvent.click(screen.getByRole('button', { name: /^Open/ }));
  await screen.findByText(/Showing 1 of 150/);
});

it('loads the tasks past the first 100 with Show more, keeps the chip counts from the server, and drops the button once all are shown', async () => {
  const many = Array.from({ length: 101 }, (_, n): Task => ({ ...base, id: n.toString(16).padStart(32, '0'), title: `Task ${n}` }));
  const counts = { open: 101, taken: 0, in_review: 0, done: 0 };
  const fetchMock = vi.fn<typeof fetch>(async input => {
    const offset = Number(new URL(String(input)).searchParams.get('offset') ?? 0);
    return new Response(JSON.stringify({ items: many.slice(offset, offset + 100), total: 101, counts, limit: 100, offset }));
  });
  vi.stubGlobal('fetch', fetchMock);
  render(<LocaleProvider initialLocale="en"><TasksPage /></LocaleProvider>);
  await screen.findByText('Task 99');
  expect(screen.queryByText('Task 100')).toBeNull();
  const more = screen.getByRole('button', { name: 'Show more' });
  more.focus();
  fireEvent.click(more);
  const loading = screen.getByRole('button', { name: /Loading/ });
  expect([loading.getAttribute('aria-disabled'), loading.hasAttribute('disabled'), document.activeElement === loading]).toEqual(['true', false, true]);
  fireEvent.click(loading);
  await screen.findByText('Task 100');
  expect(fetchMock.mock.calls.filter(([input]) => String(input).includes('offset=')).length).toBe(1);
  await waitFor(() => expect(document.activeElement?.closest('li')?.textContent).toContain('Task 100'));
  expect(String(fetchMock.mock.calls.at(-1)?.[0])).toMatch(/offset=100$/);
  expect(screen.queryByRole('button', { name: 'Show more' })).toBeNull();
  expect(screen.getByRole('button', { name: /^All/ }).textContent).toContain('101');
});

function mountPaged(first: Task[], second: Task[], path = '/tasks') {
  window.history.replaceState(null, '', path);
  const counts = { open: first.length + second.length, taken: 0, in_review: 0, done: 0 };
  vi.stubGlobal('fetch', vi.fn<typeof fetch>(async input => {
    const offset = Number(new URL(String(input)).searchParams.get('offset') ?? 0);
    return new Response(JSON.stringify({ items: offset ? second : first, total: first.length + second.length, counts, limit: 100, offset }));
  }));
  render(<LocaleProvider initialLocale="en"><TasksPage /></LocaleProvider>);
}
const numbered = (n: number, patch: Partial<Task> = {}): Task => ({ ...base, id: n.toString(16).padStart(32, '0'), title: `Task ${n}`, ...patch });

it('drops the focus target when Show more adds no visible card, so a later filter change does not jump to a card', async () => {
  const other = { id: 'p2', title: 'other', repo_url: null };
  mountPaged(Array.from({ length: 100 }, (_, n) => numbered(n)), [numbered(100, { project: other })], '/tasks?project=p1');
  await screen.findByText('Task 99');
  fireEvent.click(screen.getByRole('button', { name: 'Show more' }));
  await waitFor(() => expect(screen.queryByRole('button', { name: /Show more|Loading/ })).toBeNull());
  fireEvent.change(screen.getAllByRole('combobox')[0]!, { target: { value: '' } });
  await screen.findByText('Task 100');
  expect(document.activeElement?.closest('li')).toBeNull();
});

it('focuses the card Show more added even when it sorts above the loaded ones', async () => {
  mountPaged(Array.from({ length: 100 }, (_, n) => numbered(n, { blocked: true })), [numbered(100)]);
  await screen.findByText('Task 99');
  fireEvent.click(screen.getByRole('button', { name: 'Show more' }));
  await screen.findByText('Task 100');
  await waitFor(() => expect(document.activeElement?.closest('li')?.textContent).toContain('Task 100'));
});

it('keeps focus on the project select when it changes while Show more is loading', async () => {
  const first = Array.from({ length: 100 }, (_, n) => numbered(n));
  window.history.replaceState(null, '', '/tasks');
  let release: () => void = () => {};
  const counts = { open: 101, taken: 0, in_review: 0, done: 0 };
  vi.stubGlobal('fetch', vi.fn<typeof fetch>(async input => {
    const offset = Number(new URL(String(input)).searchParams.get('offset') ?? 0);
    if (offset) await new Promise<void>(resolve => { release = resolve; });
    return new Response(JSON.stringify({ items: offset ? [numbered(100)] : first, total: 101, counts, limit: 100, offset }));
  }));
  render(<LocaleProvider initialLocale="en"><TasksPage /></LocaleProvider>);
  await screen.findByText('Task 99');
  fireEvent.click(screen.getByRole('button', { name: 'Show more' }));
  const select = screen.getAllByRole('combobox')[0]!;
  select.focus();
  fireEvent.change(select, { target: { value: 'p1' } });
  select.focus();
  await act(async () => { release(); });
  await waitFor(() => expect(screen.queryByRole('button', { name: /Loading/ })).toBeNull());
  expect(document.activeElement).toBe(select);
});

it('renders a backtick span in the card criteria as code without the backticks', async () => {
  mount([{ ...base, id: 'f'.repeat(32), title: 'Backtick card', acceptance_criteria: '- `uv sync --extra dev` passes' }]);
  const card = (await screen.findByRole('button', { name: 'Backtick card' })).closest('article') as HTMLElement;
  expect(codes(card)).toEqual(['uv sync --extra dev']);
  expect(card.textContent).not.toContain('`');
});
