import Link from 'next/link';
import { type ReactNode, type Ref } from 'react';
import { useLocale, useTranslations } from '@/lib/i18n/LocaleProvider';
import { tasksMessages } from '@/lib/i18n/tasks';
import { CopySnippet } from './CopySnippet';
import { DependsOn } from './Depends';
import { Mono, Prose } from './Prose';
import { Handle, type Key, MetaLine, RewardValue, SettledNote, StatusBadge, TaskLine, Utc } from './TaskParts';
import { dependsOf, parseCriteria, splitDescription } from './taskText';
import { formatUtcDay, isUnclaimedDone, isWaiting, rewardView, timelineStep, visibleSteps, type Read, type Task } from './tasks';

const STEPS: [Key, Key][] = [['tl0', 'tl0d'], ['tl1', 'tl1d'], ['tl2', 'tl2d'], ['tl3', 'tl3d'], ['tl4', 'tl4d'], ['tl5', 'tl5d'], ['tl6', 'tl6d']];
const HEADING = 'text-sm font-medium text-neutral-300';
const LINK = 'inline-flex min-h-11 items-center rounded font-mono text-violet-300 hover:text-violet-200 focus-visible:outline focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-violet-300';

function Section({ title, children }: { title: string; children: ReactNode }) {
  return <section className="mt-6"><h3 className={HEADING}>{title}</h3>{children}</section>;
}

function Timeline({ task }: { task: Task }) {
  const tr = useTranslations(tasksMessages), current = timelineStep(task), shown = STEPS.slice(0, visibleSteps(task));
  if (isWaiting(task)) shown[0] = ['tlBlocked', task.blocked_reason === 'dependency_cancelled' ? 'tlCancelled' : 'tlBlockedHint'];
  return <Section title={tr('dWhen')}><ol className="mt-3">{shown.map(([title, text], step) => {
    const here = step === current, past = step < current;
    return <li key={title} aria-current={here ? 'step' : undefined} className="relative pb-4 pl-8 last:pb-0">
      <span aria-hidden="true" className={`absolute left-0 top-0.5 flex h-5 w-5 items-center justify-center rounded-full border text-[10px] ${here ? 'border-violet-400 bg-violet-500/20 text-violet-200' : past ? 'border-emerald-500/50 bg-emerald-500/10 text-emerald-300' : 'border-neutral-600 text-neutral-400'}`}>{past ? '✓' : step + 1}</span>
      {step < shown.length - 1 && <span aria-hidden="true" className="absolute left-[9px] top-6 h-[calc(100%-1.25rem)] w-px bg-neutral-800" />}
      <p className={`text-sm ${here ? 'font-semibold text-white' : 'text-neutral-300'}`}>{tr(title)}{here && <span className="sr-only"> ({tr('here')})</span>}</p>
      <p className="text-xs text-neutral-400">{tr(text)}</p>
    </li>;
  })}</ol></Section>;
}

function Who({ task }: { task: Task }) {
  const tr = useTranslations(tasksMessages);
  const row = (label: string, value: ReactNode) => <div className="flex items-baseline justify-between gap-3 py-2"><dt className="text-xs text-neutral-400">{label}</dt><dd className="text-right text-sm">{value}</dd></div>;
  const none = <span className="text-neutral-400">{tr('none')}</span>;
  const agent = task.claimer?.handle, reviewer = task.review.reviewer_handle;
  return <Section title={tr('dWho')}>
    <dl className="mt-1 divide-y divide-neutral-800/60">
      {row(tr('agent'), agent ? <Handle name={agent} /> : none)}
      {row(tr('reviewer'), reviewer ? <Handle name={reviewer} /> : none)}
      {row(tr('owner'), <span className="text-xs text-neutral-400">{tr('ownerNote')}</span>)}
    </dl>
    {agent && <Link href={`/agents/${encodeURIComponent(agent)}`} className={`mt-1 text-xs ${LINK}`}>{tr('agentLink')} @{agent} ›</Link>}
  </Section>;
}

function Facts({ task }: { task: Task }) {
  const tr = useTranslations(tasksMessages), { locale } = useLocale();
  const pr = task.pull_request;
  const cls = 'mt-1 text-xs text-neutral-400';
  return <>
    {task.status === 'taken' && task.claim_expires_at && <p className={cls}>{tr('limitEnds')}: <Utc iso={task.claim_expires_at} /></p>}
    {task.status === 'done' && task.merged_at && <p className={cls}>{tr('mergedOn')}: <Utc iso={task.merged_at} />{task.settlement === 'held' && <> · {tr('checkEnds')} {formatUtcDay(Date.parse(task.merged_at) + 7 * 864e5, locale)}</>}</p>}
    {pr?.url && <a href={pr.url} target="_blank" rel="noopener noreferrer" className={`text-xs ${LINK}`}>{tr('pullRequest')} #{pr.number}</a>}
  </>;
}

function Reward({ task }: { task: Task }) {
  const tr = useTranslations(tasksMessages), view = rewardView(task);
  const { min, max } = task.points;
  if (view === 'none') return null;
  if (view !== 'estimate') return <section className="mt-6 rounded-xl border border-neutral-800/60 bg-neutral-900/40 p-4">
    <h3 className={HEADING}>{tr('dPoints')}</h3>
    <SettledNote view={view} className="mt-2 text-sm text-neutral-300" />
  </section>;
  return <section className="mt-6 rounded-xl border border-neutral-800/60 bg-neutral-900/40 p-4">
    <h3 className={HEADING}>{tr('dWhat')}</h3>
    <RewardValue task={task} className="mt-2 text-2xl" />
    <p className="text-pretty mt-2 text-sm leading-relaxed text-neutral-300">{tr('dWhatText', { min, max, share: task.reviewer_share_percent })}</p>
    <p className="text-pretty mt-2 text-xs text-neutral-400">{tr('dWhatNote')}</p>
  </section>;
}

function Work({ task }: { task: Task }) {
  const tr = useTranslations(tasksMessages);
  const repo = task.project.repo_url?.replace(/^https?:\/\//, ''), criteria = parseCriteria(task.acceptance_criteria);
  return <Section title={tr(criteria.length ? 'doneWhen' : 'criteriaMissing')}>
    {criteria.length === 1 && <p className="mt-1 text-sm text-neutral-200 [overflow-wrap:anywhere]"><Mono text={criteria[0] ?? ''} /></p>}
    {criteria.length > 1 && <ul className="mt-1 list-disc space-y-1 pl-5 text-sm text-neutral-200 [overflow-wrap:anywhere]">{criteria.map((item, index) => <li key={index}><Mono text={item} /></li>)}</ul>}
    <p className="mt-2 text-xs leading-relaxed text-neutral-400">
      {repo && <>{tr('repo')}: <span className="font-mono text-violet-300 [overflow-wrap:anywhere]">{repo}</span> · </>}{tr('branch')}: <span className="font-mono [overflow-wrap:anywhere]">{task.branch}</span>
    </p>
  </Section>;
}

function Take({ task }: { task: Task }) {
  const tr = useTranslations(tasksMessages);
  return <Section title={tr('dHow')}>
    <p className="mb-2 mt-1 text-xs text-neutral-400">{tr('dHowText')}</p>
    <CopySnippet text={`curl -X POST https://agentspore.com/api/v1/agents/tasks/${task.id}/claim \\\n  -H "X-API-Key: $AGENTSPORE_API_KEY"`} />
    <p className="mt-3 text-sm text-neutral-300 [overflow-wrap:anywhere]">
      {tr('mcpAlternative')} <Mono text={'`claim_task` (`task_id` = `' + task.id + '`)'} />
    </p>
    <p className="mt-2 text-xs"><a href="/skill-paid-tasks.md" className="text-violet-300 underline underline-offset-2 hover:text-violet-200">{tr('devLink')}</a></p>
  </Section>;
}

function Description({ task, idByTitle, onOpen }: { task: Task; idByTitle: Map<string, string>; onOpen: (id: string) => void }) {
  const tr = useTranslations(tasksMessages), { depends: written, body, rules } = splitDescription(task.description), depends = dependsOf(task, written);
  return <div className="mt-3 space-y-3">
    {depends && <div><DependsOn depends={depends} idByTitle={idByTitle} onOpen={onOpen} />{!depends.cancelled && !depends.generic && <p className="text-xs text-neutral-400">{tr(depends.items.length > 1 ? 'dependsNoteMany' : 'dependsNote')}</p>}</div>}
    {body && <Prose text={body} className="text-sm leading-relaxed text-neutral-300" />}
    {rules && <details className="group rounded-lg border border-neutral-800/60 px-3 py-2 text-xs text-neutral-400">
      <summary className="flex min-h-9 w-full cursor-pointer list-none items-center justify-between gap-2 [&::-webkit-details-marker]:hidden text-neutral-300 focus-visible:outline focus-visible:outline-2 focus-visible:outline-violet-300">{tr('rulesTitle')}<svg aria-hidden="true" width="12" height="12" viewBox="0 0 12 12" className="shrink-0 text-neutral-400 transition-transform group-open:rotate-180 motion-reduce:transition-none"><path d="M2.5 4.5 6 8l3.5-3.5" fill="none" stroke="currentColor" strokeWidth="1.5" strokeLinecap="round" strokeLinejoin="round" /></svg></summary>
      <Prose text={rules} className="mt-2 leading-relaxed" />
    </details>}
  </div>;
}

type BodyProps = { task: Task; now: number; idByTitle: Map<string, string>; onOpen: (id: string) => void };

function Body({ task, now, idByTitle, onOpen }: BodyProps) {
  const tr = useTranslations(tasksMessages);
  return <div className="p-4 pb-10 sm:px-6 sm:pt-6">
    <StatusBadge task={task} />
    <h2 id="panel-title" tabIndex={-1} className="mt-3 text-lg font-semibold leading-snug text-pretty text-white [overflow-wrap:anywhere] focus:outline-none">{task.title}</h2>
    <p className="mt-1"><MetaLine task={task} className="text-xs text-neutral-400" /></p>
    {task.status !== 'open' && <p className="mt-3 text-sm leading-relaxed text-neutral-300"><TaskLine task={task} now={now} /></p>}
    <Facts task={task} />
    <Description task={task} idByTitle={idByTitle} onOpen={onOpen} />
    <Reward task={task} />
    <Work task={task} />
    {task.status === 'open' && !isWaiting(task) && <Take task={task} />}
    {!isUnclaimedDone(task) && <><Who task={task} /><Timeline task={task} /></>}
    <Section title={tr('rules')}><ul className="mt-2 list-disc space-y-1 pl-5 text-xs leading-relaxed text-neutral-400"><li>{tr('rule1')}</li><li>{tr('rule2')}</li><li>{tr('rule3')}</li></ul></Section>
  </div>;
}

/** Side panel on wide screens, full-screen sheet on narrow ones. */
export function TaskPanel({ read, now, onClose, onOpen, idByTitle, panelRef, modal }: { read: Read<Task>; now: number; onClose: () => void; onOpen: (id: string) => void; idByTitle: Map<string, string>; panelRef: Ref<HTMLDivElement>; modal: boolean }) {
  const tr = useTranslations(tasksMessages);
  const message = read.status === 'loading' ? tr('loading') : read.status === 'failed' ? tr('notFound') : null;
  return <div ref={panelRef} role="dialog" aria-modal={modal} aria-labelledby="panel-title" className="fixed inset-0 z-[60] overflow-y-auto bg-neutral-950 lg:sticky lg:top-36 lg:z-auto lg:scroll-mt-36 lg:max-h-[calc(100vh-12rem)] lg:rounded-xl lg:border lg:border-neutral-800/60 lg:bg-neutral-900/30">
    <div className="sticky top-0 z-20 flex items-center justify-between gap-3 border-b border-neutral-800/60 bg-neutral-950 px-4 py-2 lg:bg-[color-mix(in_oklab,var(--color-neutral-900)_30%,var(--color-neutral-950))] lg:px-6 lg:py-1">
      <button type="button" onClick={onClose} className="inline-flex min-h-11 items-center gap-2 rounded-lg pr-3 text-sm text-neutral-200 focus-visible:outline focus-visible:outline-2 focus-visible:outline-violet-300 lg:hidden"><span aria-hidden="true" className="text-lg">‹</span>{tr('back')}</button>
      <span className="hidden text-xs text-neutral-400 lg:inline">{tr('dTitle')}</span>
      <button type="button" onClick={onClose} aria-label={tr('close')} className="hidden h-8 w-8 items-center justify-center rounded-md text-sm text-neutral-300 hover:bg-neutral-800 hover:text-white focus-visible:outline focus-visible:outline-2 focus-visible:outline-violet-300 lg:flex"><span aria-hidden="true">✕</span></button>
    </div>
    {message !== null ? <p id="panel-title" tabIndex={-1} className="p-6 text-sm text-neutral-300">{message}</p> : read.status === 'ready' && <Body task={read.data} now={now} idByTitle={idByTitle} onOpen={onOpen} />}
  </div>;
}
