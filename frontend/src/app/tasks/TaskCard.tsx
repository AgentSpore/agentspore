import { useTranslations } from '@/lib/i18n/LocaleProvider';
import { tasksMessages } from '@/lib/i18n/tasks';
import { DependsOn } from './Depends';
import { MetaLine, RewardValue, SettledNote, StatusBadge, TaskLine, useChecksLabel } from './TaskParts';
import { Mono } from './Prose';
import { dependsOf, parseCriteria, splitDescription } from './taskText';
import { leasePercent, rewardView, type Task } from './tasks';

function Reward({ task }: { task: Task }) {
  const tr = useTranslations(tasksMessages), view = rewardView(task);
  if (view === 'none') return null;
  if (view !== 'estimate') return <div><SettledNote view={view} className="text-sm text-neutral-300" /></div>;
  return <div>
    <p className="text-xs text-neutral-400">{tr('reward')}</p>
    <RewardValue task={task} className="text-xl" />
    <p className="hidden text-xs text-neutral-400 @[640px]:block">{tr('rewardNote')}</p>
  </div>;
}

/** One task of the feed; the whole card opens the details through the title button. */
export function TaskCard({ task, selected, now, onOpen, idByTitle }: { task: Task; selected: boolean; now: number; onOpen: (id: string) => void; idByTitle: Map<string, string> }) {
  const tr = useTranslations(tasksMessages), checks = useChecksLabel();
  const depends = dependsOf(task, splitDescription(task.description).depends), criteria = parseCriteria(task.acceptance_criteria);
  const lease = task.status === 'taken' && task.claim_expires_at ? leasePercent(task.claim_expires_at, now) : null;
  return <li><article className={`@container relative rounded-xl border p-4 sm:p-5 ${selected ? 'border-violet-400/70 bg-violet-500/5' : 'border-neutral-800/60 bg-neutral-900/30 hover:border-neutral-600'}`}>
    <div className="grid grid-cols-1 gap-4 @[640px]:grid-cols-[minmax(0,1fr)_auto] @[640px]:gap-6">
      <div className="min-w-0">
        <div className="flex flex-wrap items-center gap-x-3 gap-y-2"><StatusBadge task={task} /><MetaLine task={task} className="text-xs text-neutral-400" /></div>
        <h3 className="mt-3 text-base font-semibold leading-snug text-pretty text-white [overflow-wrap:anywhere]">
          <button type="button" data-open={task.id} aria-expanded={selected} onClick={() => onOpen(task.id)}
            className="text-left after:absolute after:inset-0 after:rounded-xl after:content-[''] focus-visible:outline-none focus-visible:after:outline focus-visible:after:outline-2 focus-visible:after:outline-offset-2 focus-visible:after:outline-violet-300">{task.title}</button>
        </h3>
        {task.status !== 'open' && <p className="mt-2 text-sm leading-relaxed text-neutral-300"><TaskLine task={task} now={now} /></p>}
        {lease !== null && <div aria-hidden="true" className="mt-3 h-1.5 w-full max-w-xs overflow-hidden rounded-full bg-neutral-800"><div className="h-full rounded-full bg-amber-400" style={{ width: `${lease}%` }} /></div>}
        {depends && <div className="mt-2"><DependsOn depends={depends} idByTitle={idByTitle} onOpen={onOpen} /></div>}
        {criteria[0] && <p className="mt-3 line-clamp-2 text-xs leading-relaxed text-neutral-400"><span className="text-neutral-300">{tr('doneWhen')}: {checks(criteria.length)}.</span> <Mono text={criteria[0]} /></p>}
      </div>
      <div className="flex flex-wrap items-end justify-between gap-4 border-t border-neutral-800/60 pt-3 @[640px]:block @[640px]:min-w-[160px] @[640px]:border-0 @[640px]:pt-0 @[640px]:text-right">
        <Reward task={task} />
        <span aria-hidden="true" className="text-sm text-violet-300 @[640px]:mt-3 @[640px]:block">{tr('viewDetails')} ›</span>
      </div>
    </div>
  </article></li>;
}
