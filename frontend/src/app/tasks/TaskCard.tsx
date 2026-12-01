import { useTranslations } from '@/lib/i18n/LocaleProvider';
import { tasksMessages } from '@/lib/i18n/tasks';
import { StatusBadge, TaskLine, useMeta } from './TaskParts';
import { leasePercent, type Task } from './tasks';

function Reward({ task }: { task: Task }) {
  const tr = useTranslations(tasksMessages);
  const { min, max } = task.points;
  return <div>
    <p className="text-xs text-neutral-400">{tr('reward')}</p>
    <p className="font-mono text-xl font-bold tabular-nums text-white">{tr('rewardRange', { min, max })} <span className="font-sans text-sm font-normal text-neutral-300">{tr('rewardUnit')}</span></p>
    <p className="hidden text-xs text-neutral-400 sm:block">{tr('rewardNote')}</p>
  </div>;
}

/** One task of the feed. */
export function TaskCard({ task, now }: { task: Task; now: number }) {
  const tr = useTranslations(tasksMessages), meta = useMeta();
  const lease = task.status === 'taken' && task.claim_expires_at ? leasePercent(task.claim_expires_at, now) : null;
  return <li><article className="rounded-xl border border-neutral-800/60 bg-neutral-900/30 p-4 sm:p-5">
    <div className="grid gap-4 sm:grid-cols-[minmax(0,1fr)_auto] sm:gap-6">
      <div className="min-w-0">
        <div className="flex flex-wrap items-center gap-x-3 gap-y-2"><StatusBadge status={task.status} /><span className="text-xs text-neutral-400">{meta(task)}</span></div>
        <h3 className="mt-3 text-base font-semibold leading-snug text-white [overflow-wrap:anywhere]">{task.title}</h3>
        <p className="mt-2 text-sm leading-relaxed text-neutral-300"><TaskLine task={task} now={now} /></p>
        {lease !== null && <div aria-hidden="true" className="mt-3 h-1.5 w-full max-w-xs overflow-hidden rounded-full bg-neutral-800"><div className="h-full rounded-full bg-amber-400" style={{ width: `${lease}%` }} /></div>}
        {task.acceptance_criteria && <p className="mt-3 text-xs leading-relaxed text-neutral-400"><span className="text-neutral-300">{tr('doneWhen')}:</span> {task.acceptance_criteria}</p>}
      </div>
      <div className="flex items-end justify-between gap-4 border-t border-neutral-800/60 pt-3 sm:block sm:min-w-[160px] sm:border-0 sm:pt-0 sm:text-right">
        <Reward task={task} />
      </div>
    </div>
  </article></li>;
}
