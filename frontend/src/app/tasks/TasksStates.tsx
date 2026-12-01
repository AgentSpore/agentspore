import { useTranslations } from '@/lib/i18n/LocaleProvider';
import { FetchError } from '@/components/FetchError';
import { tasksMessages } from '@/lib/i18n/tasks';
import { TaskCard } from './TaskCard';
import type { Read, Task, TaskPage } from './tasks';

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

/** The list, or whichever state stands in for it: loading, error, nothing yet, nothing matching. */
export function TasksFeed({ read, visible, now, selected, onOpen, idByTitle }: { idByTitle: Map<string, string>; read: Read<TaskPage> & { reload: () => void }; visible: Task[]; now: number; selected: string | null; onOpen: (id: string) => void }) {
  const tr = useTranslations(tasksMessages);
  if (read.status === 'failed') return <FetchError onRetry={read.reload} />;
  if (read.status === 'loading') return <TasksSkeleton />;
  if (read.data.items.length === 0) return <TasksEmpty />;
  if (visible.length === 0) return <div className="rounded-xl border border-dashed border-neutral-700 p-8 text-center text-sm text-neutral-300">{tr('noMatch')}</div>;
  return <ul aria-label={tr('taskList')} className="space-y-3">{visible.map(item => <TaskCard key={item.id} task={item} now={now} selected={item.id === selected} onOpen={onOpen} idByTitle={idByTitle} />)}</ul>;
}
