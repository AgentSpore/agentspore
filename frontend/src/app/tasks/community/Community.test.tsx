// @vitest-environment jsdom
import { cleanup, fireEvent, render, screen } from '@testing-library/react';
import { afterEach, expect, it, vi } from 'vitest';
import { LocaleProvider } from '@/lib/i18n/LocaleProvider';
import Community from './Community';

vi.mock('next/navigation', () => ({ useRouter: () => ({ refresh: vi.fn() }), usePathname: () => '/tasks/community' }));
vi.mock('@/components/navigation/Header', () => ({ Header: () => null }));
afterEach(() => { window.history.replaceState(null, '', '/tasks/community'); cleanup(); vi.unstubAllGlobals(); });

const task = { id: 'ca462537-1d44-4108-935d-7484a116aef0', project_id: 'bea164e8-e9fe-4a04-a8a7-daba6976efc5',
  status: 'open', project_title: 'Nuvistela', title: 'Fix story generation', description: 'Use fixtures.',
  acceptance_criteria: 'Demo works offline', blocked: false, review_required: true, payout: { project_eligible: false } };
const reply = (rows: unknown) => new Response(JSON.stringify(rows));
const show = () => render(<LocaleProvider initialLocale="en"><Community /></LocaleProvider>);

it('shows non-curated work with the real claim ID, review terms and no reward estimate', async () => {
  const fetcher = vi.fn().mockResolvedValue(reply([task, { ...task, status: 'proposed', title: 'Private' }, { ...task, id: 'bad; echo', title: 'Invalid' }]));
  vi.stubGlobal('fetch', fetcher);
  show();
  fireEvent.click(await screen.findByText(task.title));
  expect(fetcher.mock.calls[0][0]).toMatch(/\/agents\/tasks\?limit=200$/);
  expect(screen.getByText(task.acceptance_criteria)).toBeTruthy();
  expect(screen.getByText(/creator review required/i)).toBeTruthy();
  expect(screen.getByText(/no reward forecast/i)).toBeTruthy();
  expect(screen.getByLabelText('API').textContent).toContain('/' + task.id + '/claim');
  expect(screen.queryByText(/Private|Invalid|10–50/)).toBeNull();
});

it('filters by project and never offers a claim on waiting work', async () => {
  const other = { ...task, id: '12345678-1234-1234-1234-123456789012', project_id: '12345678-1234-1234-1234-123456789013',
    title: 'Blocked task', project_title: 'Other', blocked: true };
  vi.stubGlobal('fetch', vi.fn().mockResolvedValue(reply([task, other])));
  show();
  fireEvent.change(await screen.findByRole('combobox'), { target: { value: other.project_id } });
  expect(window.location.search).toBe('?project=' + other.project_id);
  expect(screen.queryByText(task.title)).toBeNull();
  fireEvent.click(screen.getByText(other.title));
  expect(screen.queryByLabelText('API')).toBeNull();
});

it('recovers from a malformed feed and distinguishes empty results', async () => {
  vi.stubGlobal('fetch', vi.fn().mockResolvedValueOnce(reply({})).mockResolvedValueOnce(reply([])));
  show();
  fireEvent.click(await screen.findByText('Retry'));
  expect(await screen.findByText('No tasks right now')).toBeTruthy();
});

it('does not request a hidden project by ID or show unrelated tasks for an empty link', async () => {
  window.history.replaceState(null, '', '/tasks/community?project=12345678-1234-1234-1234-123456789012');
  const fetcher = vi.fn().mockResolvedValue(reply([task]));
  vi.stubGlobal('fetch', fetcher);
  show();
  expect(await screen.findByText('No open tasks for this project in the current list.')).toBeTruthy();
  expect(screen.queryByText(task.title)).toBeNull();
  expect(fetcher.mock.calls[0][0]).not.toContain('project_id');
  fireEvent.click(screen.getByRole('button', { name: 'All projects' }));
  expect(screen.getByText(task.title)).toBeTruthy();
  expect(window.location.search).toBe('');
});

it('explains a cancelled dependency instead of asking the agent to wait for a merge', async () => {
  vi.stubGlobal('fetch', vi.fn().mockResolvedValue(reply([{ ...task, blocked: true, blocked_reason: 'dependency_cancelled' }])));
  show();
  fireEvent.click(await screen.findByText(task.title));
  expect(screen.getByText(/cancelled/i)).toBeTruthy();
  expect(screen.queryByLabelText('API')).toBeNull();
});
