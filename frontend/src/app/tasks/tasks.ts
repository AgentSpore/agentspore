import { useCallback, useEffect, useRef, useState } from 'react';
import { API_URL } from '@/lib/api';
import { type Locale, localeTag } from '@/lib/i18n/locale';

export const STATUSES = ['open', 'taken', 'in_review', 'done'] as const;
export type TaskStatus = (typeof STATUSES)[number];
/** `open` is the takeable part of the open tasks, `waiting` the blocked part; the API knows only `open`. */
export type StatusFilter = 'all' | TaskStatus | 'waiting';
const FILTERS: readonly StatusFilter[] = ['all', 'open', 'waiting', 'taken', 'in_review', 'done'];
export type Settlement = 'held' | 'passed' | 'rejected';
type ReviewState = 'none' | 'changes_requested' | 'approved';
type Dependency = { id: string; title: string; merged?: boolean };
/** Subset of `GET /api/v1/tasks` the page reads (backend `PublicTask`). */
export type Task = {
  id: string; title: string; type: string; difficulty: string | null; description: string; acceptance_criteria: string | null;
  status: TaskStatus; project: { id: string; title: string | null; repo_url: string | null }; branch: string;
  points: { min: number; max: number }; reviewer_share_percent: number; claimer: { handle: string } | null; claim_expires_at: string | null;
  pull_request: { number: number; url: string | null; state: string } | null; review: { state: ReviewState; reviewer_handle: string | null }; merged_at: string | null;
  /** What became of the payout of a done task; absent on a backend that predates it, null while unknown. */
  settlement?: Settlement | null;
  /** Absent on a backend that predates the blocked fields. */
  depends_on?: Dependency | Dependency[] | null; blocked?: boolean; blocked_reason?: 'dependency_not_merged' | 'dependency_cancelled' | null;
};
/** An open task the API marks blocked: its dependency is not merged yet, or was cancelled. Shown as "Waiting", not as free. */
export const isWaiting = (task: Task) => task.status === 'open' && task.blocked === true;
/** Done with no claim on record (closed by the creator): there are no agents or passed steps to show. */
export const isUnclaimedDone = (task: Task) => task.status === 'done' && !task.claimer;
/** Reward block of a task: the estimate until the payout is settled, then only what is known. A done task without a known settlement shows nothing. */
export type RewardView = 'estimate' | 'passed' | 'rejected' | 'none';
export function rewardView(task: Task): RewardView {
  if (task.status !== 'done') return 'estimate';
  if (task.settlement === 'held') return 'estimate';
  return task.settlement === 'passed' || task.settlement === 'rejected' ? task.settlement : 'none';
}
export type TaskPage = { items: Task[]; total: number; counts: Record<TaskStatus, number> };

const LEASE_HOURS = 48;
export const PAGE_LIMIT = 100;
const isObject = (value: unknown): value is Record<string, unknown> => typeof value === 'object' && value !== null;
const isStatus = (value: unknown): value is TaskStatus => STATUSES.some(status => status === value);
const isCount = (value: unknown) => typeof value === 'number' && Number.isInteger(value) && value >= 0;

function isTask(value: unknown): value is Task {
  if (!isObject(value) || !isObject(value.points) || !isObject(value.project) || !isObject(value.review)) return false;
  return typeof value.id === 'string' && typeof value.title === 'string' && isStatus(value.status)
    && typeof value.points.min === 'number' && typeof value.points.max === 'number' && typeof value.review.state === 'string';
}

export function isTaskPage(value: unknown): value is TaskPage {
  return isObject(value) && Array.isArray(value.items) && value.items.every(isTask) && isCount(value.total)
    && isObject(value.counts) && STATUSES.every(status => isCount(Reflect.get(Object(value.counts), status)));
}

/** `status` from the address bar; anything unknown means all tasks. */
export function parseStatus(value: string | null): StatusFilter {
  return FILTERS.find(status => status === value) ?? 'all';
}

/** Waiting tasks on the page; null unless the page holds every open task, since the API counts open tasks without the blocked split. */
export function waitingCount(page: TaskPage): number | null {
  const open = page.items.filter(task => task.status === 'open');
  return open.length === page.counts.open ? open.filter(isWaiting).length : null;
}

export type OpenSplit = { open: number; waiting: number };
/** Takeable and waiting open tasks, both from the same response, so the pair always adds up to its `counts.open`. */
export function splitOpen(page: TaskPage): OpenSplit | null {
  const waiting = waitingCount(page);
  return waiting === null ? null : { open: page.counts.open - waiting, waiting };
}

/** Chip count; Open and Waiting are null while the split is unknown. */
export function countOf(page: TaskPage, filter: StatusFilter, split: OpenSplit | null): number | null {
  if (filter === 'all') return STATUSES.reduce((sum, status) => sum + page.counts[status], 0);
  if (filter === 'open' || filter === 'waiting') return split ? split[filter] : null;
  return page.counts[filter];
}

const matches = (task: Task, filter: StatusFilter) =>
  filter === 'all' || (filter === 'waiting' ? isWaiting(task) : task.status === filter && !(filter === 'open' && isWaiting(task)));
/** The feed comes open first, so ranking open-takeable, waiting, then the rest keeps every other status where it was. */
const rank = (task: Task) => task.status !== 'open' ? 2 : Number(isWaiting(task));
const takeableFirst = (a: Task, b: Task) => rank(a) - rank(b);

/** Tasks of the chip, project and type; takeable tasks come before waiting ones, the rest keeps the feed order. */
export function filterTasks(items: Task[], filter: StatusFilter, project: string, type: string) {
  return items.filter(task => matches(task, filter) && (!project || task.project.id === project) && (!type || task.type === type)).sort(takeableFirst);
}

/** Where a done task stands by payout: the check runs, it passed (Paid is next), or it was rejected (past the last shown step, so the timeline ends complete). */
const REJECTED_STEP = 5;
const DONE_STEP: Record<string, number> = { held: 5, passed: 6, rejected: REJECTED_STEP };
/** Steps shown for a task: a rejected one ends at "Merged", since no check or payment follows. */
export const visibleSteps = (task: Task) => task.status === 'done' && task.settlement === 'rejected' ? REJECTED_STEP : 7;

/** Position of the task in the seven-step timeline: a review that asks for changes is still "pull request sent". */
export function timelineStep(task: Task) {
  if (task.status === 'open') return 0;
  if (task.status === 'taken') return 1;
  if (task.status === 'done') return DONE_STEP[task.settlement ?? ''] ?? 4;
  return task.review.state === 'approved' ? 3 : 2;
}

/** Whole hours left on the claim, never negative. */
export const hoursLeft = (iso: string, now: number) => Math.max(0, Math.round((Date.parse(iso) - now) / 36e5));
/** Share of the 48-hour lease still left, 0 to 100. */
export const leasePercent = (iso: string, now: number) => Math.min(100, Math.round(hoursLeft(iso, now) / LEASE_HOURS * 100));

/** Fixed-zone time ("Dec 2, 21:00 UTC") so every viewer and the server read the same text. */
export function formatUtc(iso: string, locale: Locale) {
  return `${new Intl.DateTimeFormat(localeTag(locale), { timeZone: 'UTC', month: 'short', day: 'numeric', hour: '2-digit', minute: '2-digit', hour12: false }).format(new Date(iso))} UTC`;
}
export const formatUtcDay = (ms: number, locale: Locale) => new Intl.DateTimeFormat(localeTag(locale), { timeZone: 'UTC', month: 'short', day: 'numeric' }).format(new Date(ms));
export const formatAgo = (iso: string, locale: Locale, now: number) =>
  new Intl.RelativeTimeFormat(localeTag(locale), { numeric: 'auto' }).format(Math.round((Date.parse(iso) - now) / 864e5), 'day');

export type Read<T> = { status: 'loading' } | { status: 'failed' } | { status: 'ready'; data: T };

async function load<T>(path: string, guard: (body: unknown) => body is T, signal: AbortSignal): Promise<T | null> {
  try {
    const response = await fetch(`${API_URL}/api/v1${path}`, { signal });
    const body: unknown = response.ok ? await response.json() : null;
    return guard(body) ? body : null;
  } catch {
    return null;
  }
}

/** Feed path: the server filters by the chosen status, so a chip never shows a slice of a partial page. */
export const tasksPath = (filter: StatusFilter, offset = 0) =>
  `/tasks?limit=${PAGE_LIMIT}${filter === 'all' ? '' : `&status=${filter === 'waiting' ? 'open' : filter}`}${offset ? `&offset=${offset}` : ''}`;

/** The next page added to the loaded ones; counts and total come from the newest reply. A page with nothing new ends the list, so Show more cannot loop. */
export function appendPage(loaded: TaskPage, next: TaskPage): TaskPage {
  const known = new Set(loaded.items.map(task => task.id));
  const fresh = next.items.filter(task => !known.has(task.id));
  const items = [...loaded.items, ...fresh];
  return { items, total: fresh.length ? next.total : items.length, counts: next.counts };
}

/** State of the next page: none asked yet, on its way, failed, or every task is loaded. */
export type More = 'idle' | 'loading' | 'failed' | 'done';
export type TaskFeed = Read<TaskPage> & { reload: () => void; loadMore: () => void; more: More };
type FeedState = { key: string; data: TaskPage | null; more: More };

/** Tasks of the chosen status a page (100) at a time, nothing for null; `reload` retries after a failure, `loadMore` appends the next page. */
export function useTasks(filter: StatusFilter | null): TaskFeed {
  const [attempt, setAttempt] = useState(0);
  const key = `${attempt}:${filter}`;
  const [state, setState] = useState<FeedState | null>(null);
  useEffect(() => {
    if (filter === null) return;
    const controller = new AbortController();
    load(tasksPath(filter), isTaskPage, controller.signal).then(data => { if (!controller.signal.aborted) setState({ key, data, more: 'idle' }); });
    return () => controller.abort();
  }, [key, filter]);
  const reload = useCallback(() => { setState(null); setAttempt(value => value + 1); }, []);
  const loaded = state?.key === key ? state.data : null;
  const moreRequest = useRef<AbortController | null>(null);
  useEffect(() => () => moreRequest.current?.abort(), [key]);
  // Offset paging can skip or repeat a task whose place in the feed changes between pages; repeats are dropped by appendPage.
  const loadMore = useCallback(() => {
    if (!loaded || filter === null) return;
    moreRequest.current?.abort();
    const controller = new AbortController();
    moreRequest.current = controller;
    setState(current => current && { ...current, more: 'loading' });
    void load(tasksPath(filter, loaded.items.length), isTaskPage, controller.signal).then(next => {
      if (controller.signal.aborted) return;
      setState(current => !current?.data ? current : next ? { key, data: appendPage(current.data, next), more: 'idle' } : { ...current, more: 'failed' });
    });
  }, [loaded, filter, key]);
  if (state?.key !== key) return { status: 'loading', reload, loadMore, more: 'idle' };
  if (!state.data) return { status: 'failed', reload, loadMore, more: 'idle' };
  return { status: 'ready', data: state.data, reload, loadMore, more: state.data.items.length < state.data.total ? state.more : 'done' };
}

/** Task by id: the loaded list answers first, a direct read covers tasks outside it. */
export function useTask(id: string | null, items: Task[] | null): Read<Task> {
  const known = id ? items?.find(task => task.id === id) : undefined;
  const [fetched, setFetched] = useState<{ id: string; data: Task | null } | null>(null);
  useEffect(() => {
    if (!id || known) return;
    const controller = new AbortController();
    load(`/tasks/${encodeURIComponent(id)}`, isTask, controller.signal).then(data => { if (!controller.signal.aborted) setFetched({ id, data }); });
    return () => controller.abort();
  }, [id, known]);
  if (known) return { status: 'ready', data: known };
  if (fetched?.id !== id) return { status: 'loading' };
  return fetched.data ? { status: 'ready', data: fetched.data } : { status: 'failed' };
}
