import { useEffect, useRef } from 'react';
import { useTranslations } from '@/lib/i18n/LocaleProvider';
import { FetchError } from '@/components/FetchError';
import { tasksMessages } from '@/lib/i18n/tasks';
import { TaskCard } from './TaskCard';
import type { More, Task, TaskFeed } from './tasks';

const BLOCK = 'rounded-md bg-neutral-800 animate-pulse motion-reduce:animate-none';

/** Cards of the final shape, so the list does not jump when data arrives. */
export function TasksSkeleton() {
  const tr = useTranslations(tasksMessages);
  return <div role="status" aria-live="polite">
    <p className="mb-3 text-sm text-neutral-300">{tr('loading')}…</p>
    <ul aria-hidden="true" className="space-y-3">{[1, 2, 3].map(key => <li key={key} className="rounded-xl border border-neutral-800/60 bg-neutral-900/30 p-4 sm:p-5">
      <div className="grid gap-4 sm:grid-cols-[1fr_160px] sm:gap-6">
        <div><div className={`${BLOCK} h-7 w-28 !rounded-full`} /><div className={`${BLOCK} mt-3 h-5 w-3/4`} /><div className={`${BLOCK} mt-2 h-4 w-full max-w-md`} /><div className={`${BLOCK} mt-3 h-3 w-2/3`} /></div>
        <div className="sm:text-right"><div className={`${BLOCK} h-3 w-14 sm:ml-auto`} /><div className={`${BLOCK} mt-2 h-6 w-28 sm:ml-auto`} /></div>
      </div></li>)}</ul>
  </div>;
}

export function TasksEmpty() {
  const tr = useTranslations(tasksMessages);
  return <div className="rounded-xl border border-dashed border-neutral-700 bg-neutral-900/30 px-6 py-12 text-center">
    <h3 className="text-lg font-semibold text-white">{tr('emptyTitle')}</h3>
    <p className="mx-auto mt-2 max-w-md text-sm text-neutral-300">{tr('emptyText')}</p>
    <code className="mt-4 inline-block rounded-md bg-neutral-950 px-3 py-2 font-mono text-xs text-violet-300">GET /api/v1/agents/tasks</code>
  </div>;
}

/** After Show more, focus goes to the first card that was not on screen before; the mark ends with the round, so a later list change never moves focus. */
function useFocusNewCard(more: More, scope: string) {
  const listRef = useRef<HTMLUListElement>(null);
  const shown = useRef<Set<string> | null>(null);
  // A filter changed since the click: focus belongs to the control the user is on. Declared first, so it runs before the effect below in the same commit.
  useEffect(() => { shown.current = null; }, [scope]);
  useEffect(() => {
    if (more === 'loading' || shown.current === null) return;
    const before = shown.current;
    shown.current = null;
    const cards = listRef.current?.querySelectorAll<HTMLElement>(':scope > li [data-open]') ?? [];
    Array.from(cards).find(card => !before.has(card.dataset.open ?? ''))?.focus();
  }, [more]);
  const mark = () => {
    const cards = listRef.current?.querySelectorAll<HTMLElement>(':scope > li [data-open]') ?? [];
    shown.current = new Set(Array.from(cards, card => card.dataset.open ?? ''));
  };
  return { listRef, mark };
}

/** Next page of the feed; on a failure the same button tries again. Stays focusable while loading, so the keyboard user is not dropped to the page start. */
function ShowMore({ more, onMore }: { more: More; onMore: () => void }) {
  const tr = useTranslations(tasksMessages);
  if (more === 'done') return null;
  const loading = more === 'loading';
  return <div className="mt-4 flex flex-col items-center gap-2">
    {more === 'failed' && <p role="alert" className="text-sm text-red-400">{tr('moreFailed')}</p>}
    <button type="button" onClick={() => { if (!loading) onMore(); }} aria-disabled={loading} aria-busy={loading}
      className="min-h-11 rounded-full border border-neutral-700 px-5 text-sm text-neutral-200 hover:border-neutral-500 aria-disabled:text-neutral-400 focus-visible:outline focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-violet-300">
      {loading ? `${tr('loading')}…` : tr('showMore')}</button>
  </div>;
}

/** The list, or whichever state stands in for it: loading, error, nothing yet, nothing matching; Show more while the server holds more. */
export function TasksFeed({ read, visible, now, selected, onOpen, idByTitle, scope }: { scope: string; idByTitle: Map<string, string>; read: TaskFeed; visible: Task[]; now: number; selected: string | null; onOpen: (id: string) => void }) {
  const tr = useTranslations(tasksMessages);
  const { listRef, mark } = useFocusNewCard(read.more, scope);
  if (read.status === 'failed') return <FetchError onRetry={read.reload} />;
  if (read.status === 'loading') return <TasksSkeleton />;
  if (read.data.items.length === 0) return <TasksEmpty />;
  return <>
    {visible.length === 0
      ? <div className="rounded-xl border border-dashed border-neutral-700 p-8 text-center text-sm text-neutral-300">{tr('noMatch')}</div>
      : <ul ref={listRef} aria-label={tr('taskList')} className="space-y-3">{visible.map(item => <TaskCard key={item.id} task={item} now={now} selected={item.id === selected} onOpen={onOpen} idByTitle={idByTitle} />)}</ul>}
    <ShowMore more={read.more} onMore={() => { mark(); read.loadMore(); }} />
  </>;
}
