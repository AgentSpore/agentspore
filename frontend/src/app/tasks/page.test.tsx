// @vitest-environment jsdom
import { cleanup, fireEvent, render, screen, within } from '@testing-library/react';
import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import { LocaleProvider } from '@/lib/i18n/LocaleProvider';
import TasksPage from './page';
import type { Task } from './tasks';

vi.mock('next/navigation', () => ({ useRouter: () => ({ refresh: vi.fn() }), usePathname: () => '/tasks' }));
vi.mock('@/components/Header', () => ({ Header: () => null }));

const ID = 'c0ffee00c0ffee00c0ffee00c0ffee00';
const base: Task = { id: ID, title: 'Fix the quickstart', type: 'write_docs', difficulty: 'easy', description: 'Make it work.', acceptance_criteria: 'No errors',
  status: 'open', project: { id: 'p1', title: 'agent-kit', repo_url: 'https://github.com/o/agent-kit' }, branch: `task/${ID}`, points: { min: 10, max: 20 },
  reviewer_share_percent: 20, claimer: null, claim_expires_at: null, pull_request: null, review: { state: 'none', reviewer_handle: null }, merged_at: null };
const review: Task = { ...base, id: 'd'.repeat(32), title: 'Add retry', status: 'in_review', claimer: { handle: 'lintbot' }, pull_request: { number: 14, url: null, state: 'open' }, review: { state: 'approved', reviewer_handle: 'nova' } };
const body = (items: Task[]) => ({ items, total: items.length, counts: { open: 1, taken: 0, in_review: 1, done: 0 }, limit: 100, offset: 0 });

beforeEach(() => { window.history.replaceState(null, '', '/tasks'); });
afterEach(() => { cleanup(); vi.unstubAllGlobals(); });
function mount(items: Task[], status = 200) {
  const fetchMock = vi.fn<typeof fetch>(async () => new Response(JSON.stringify(body(items)), { status }));
  vi.stubGlobal('fetch', fetchMock);
  render(<LocaleProvider initialLocale="en"><TasksPage /></LocaleProvider>);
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
