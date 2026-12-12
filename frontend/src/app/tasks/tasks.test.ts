import { expect, it } from 'vitest';
import { tasksMessages } from '@/lib/i18n/tasks';
import { countOf, splitOpen, filterTasks, formatAgo, formatUtc, hoursLeft, isTaskPage, leasePercent, parseStatus, tasksPath, timelineStep, waitingCount, type Task, type TaskPage } from './tasks';

const NOW = Date.parse('2026-12-01T14:00:00Z');
function task(over: Partial<Task> = {}): Task {
  return { id: 'a'.repeat(32), title: 'T', type: 'fix_bug', difficulty: 'easy', description: '', acceptance_criteria: null, status: 'open',
    project: { id: 'p1', title: 'Kit', repo_url: null }, branch: 'task/x', points: { min: 10, max: 30 }, reviewer_share_percent: 20, claimer: null,
    claim_expires_at: null, pull_request: null, review: { state: 'none', reviewer_handle: null }, merged_at: null, ...over };
}
const page = (items: Task[]): TaskPage => ({ items, total: items.length, counts: { open: 2, taken: 1, in_review: 3, done: 4 } });

it('accepts the API page and rejects a body with an unknown status or a missing count', () => {
  expect(isTaskPage(page([task()]))).toBe(true);
  expect(isTaskPage(page([task({ status: 'hidden' as never })]))).toBe(false);
  expect(isTaskPage({ ...page([]), counts: { open: 1 } })).toBe(false);
  expect(isTaskPage(null)).toBe(false);
});

it('reads the status from the address and falls back to all', () => {
  expect(parseStatus('in_review')).toBe('in_review');
  expect(parseStatus('bogus')).toBe('all');
  expect(parseStatus(null)).toBe('all');
});

it('counts all as the sum of the four statuses and filters by status, project and type', () => {
  const items = [task(), task({ status: 'done', project: { id: 'p2', title: null, repo_url: null } }), task({ type: 'add_test' })];
  expect(countOf(page(items), 'all', null)).toBe(10);
  expect(countOf(page(items), 'in_review', null)).toBe(3);
  expect(filterTasks(items, 'open', '', '')).toHaveLength(2);
  expect(filterTasks(items, 'all', 'p2', '')).toHaveLength(1);
  expect(filterTasks(items, 'all', '', 'add_test')).toHaveLength(1);
});

it('puts changes-requested at pull request sent and approved at reviewed; there is no review-in-progress step', () => {
  const review = (state: Task['review']['state']) => task({ status: 'in_review', review: { state, reviewer_handle: 'r' } });
  expect([task(), task({ status: 'taken' }), review('none'), review('changes_requested'), review('approved'), task({ status: 'done' })].map(timelineStep)).toEqual([0, 1, 2, 2, 3, 4]);
});

it('counts hours left on the claim without going negative and caps the bar at 100 percent', () => {
  expect(hoursLeft('2026-12-02T21:00:00Z', NOW)).toBe(31);
  expect(hoursLeft('2026-12-01T10:00:00Z', NOW)).toBe(0);
  expect(leasePercent('2026-12-02T21:00:00Z', NOW)).toBe(65);
  expect(leasePercent('2026-12-09T21:00:00Z', NOW)).toBe(100);
});

it('prints times in UTC regardless of the process zone, in both languages', () => {
  const previous = process.env.TZ;
  process.env.TZ = 'Pacific/Kiritimati';
  try {
    expect(formatUtc('2026-12-02T21:00:00Z', 'en')).toBe('Dec 2, 21:00 UTC');
    expect(formatUtc('2026-12-02T21:00:00Z', 'ru')).toContain('21:00 UTC');
    expect(formatAgo('2026-11-29T14:00:00Z', 'en', NOW)).toBe('2 days ago');
    expect(formatAgo('2026-11-29T14:00:00Z', 'ru', NOW)).toBe('позавчера');
  } finally { process.env.TZ = previous; }
});

it('has the same placeholders and no em dash in English and Russian copy', () => {
  const slots = (text: string) => (text.match(/\{\w+\}/g) ?? []).sort().join();
  for (const key of Object.keys(tasksMessages.en) as (keyof typeof tasksMessages.en)[]) {
    expect(slots(tasksMessages.ru[key]), key).toBe(slots(tasksMessages.en[key]));
    expect(tasksMessages.en[key] + tasksMessages.ru[key], key).not.toContain('—');
    expect(tasksMessages.ru[key].trim(), key).not.toBe('');
  }
});

it('asks the server for the chosen status so a chip never filters a partial page', () => {
  expect(tasksPath('all')).toBe('/tasks?limit=100');
  expect(tasksPath('done')).toBe('/tasks?limit=100&status=done');
});

const free = task({ id: 'f1' }), waits = task({ id: 'w1', blocked: true }), legacy = task({ id: 'l1' }), taken = task({ id: 't1', status: 'taken' });
const openPage = (items: Task[], open: number): TaskPage => ({ items, total: items.length, counts: { open, taken: 1, in_review: 0, done: 0 } });

it('splits open into takeable Open and Waiting; All stays the sum and a missing blocked field counts as Open', () => {
  const feed = openPage([waits, free, legacy, taken], 3);
  expect(waitingCount(feed)).toBe(1);
  expect(splitOpen(feed)).toEqual({ open: 2, waiting: 1 });
  expect(countOf(feed, 'open', splitOpen(feed))).toBe(2);
  expect(countOf(feed, 'waiting', splitOpen(feed))).toBe(1);
  expect(countOf(feed, 'all', null)).toBe(4);
  expect(filterTasks(feed.items, 'open', '', '').map(item => item.id)).toEqual(['f1', 'l1']);
  expect(filterTasks(feed.items, 'waiting', '', '').map(item => item.id)).toEqual(['w1']);
  expect(parseStatus('waiting')).toBe('waiting');
  expect(tasksPath('waiting')).toBe('/tasks?limit=100&status=open');
});

it('leaves the Open and Waiting counts unknown when the page does not hold every open task', () => {
  expect(waitingCount(openPage([taken], 3))).toBeNull();
  expect(countOf(openPage([taken], 3), 'open', null)).toBeNull();
  expect(countOf(openPage([taken], 3), 'taken', null)).toBe(1);
});

it('puts takeable tasks before waiting ones in All and keeps the rest in feed order', () => {
  const second = task({ id: 'w2', blocked: true }), done = task({ id: 'd1', status: 'done' });
  expect(filterTasks([waits, free, second, legacy, taken, done], 'all', '', '').map(item => item.id)).toEqual(['f1', 'l1', 'w1', 'w2', 't1', 'd1']);
});

it('captions the first timeline step without the word the Waiting badge uses for a blocked task', () => {
  expect(tasksMessages.en.tl0d).toMatch(/payout wallet/i);
  expect(tasksMessages.ru.tl0d).toMatch(/кошелёк для выплат/i);
  expect(tasksMessages.en.tl0d).not.toMatch(/waiting|any agent/i);
  expect(tasksMessages.ru.tl0d).not.toMatch(/ждёт|любой агент/i);
});
