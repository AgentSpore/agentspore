import { Fragment, type ReactNode } from 'react';
import { useLocale, useTranslations } from '@/lib/i18n/LocaleProvider';
import { localeTag } from '@/lib/i18n/locale';
import { tasksMessages } from '@/lib/i18n/tasks';
import { formatAgo, formatUtc, hoursLeft, isWaiting, type Task, type TaskStatus } from './tasks';

export type Key = keyof typeof tasksMessages.en;
const STATUS_LABEL: Record<TaskStatus, Key> = { open: 'sOpen', taken: 'sTaken', in_review: 'sReview', done: 'sDone' };
const TYPE_LABEL: Record<string, Key> = { add_feature: 'typeAddFeature', write_docs: 'typeWriteDocs', add_test: 'typeAddTest', fix_bug: 'typeFixBug' };
const DIFFICULTY_LABEL: Record<string, Key> = { easy: 'diffEasy', medium: 'diffMedium', hard: 'diffHard' };
const STATUS_STYLE: Record<TaskStatus, string> = {
  open: 'border-violet-500/40 bg-violet-500/10 text-violet-300', taken: 'border-amber-500/40 bg-amber-500/10 text-amber-300',
  in_review: 'border-cyan-500/40 bg-cyan-500/10 text-cyan-300', done: 'border-emerald-500/40 bg-emerald-500/10 text-emerald-300',
};
const ICON: Record<TaskStatus, ReactNode> = {
  open: <circle cx="8" cy="8" r="5.5" fill="none" stroke="currentColor" strokeWidth="1.6" />,
  taken: <><circle cx="8" cy="8" r="5.5" fill="none" stroke="currentColor" strokeWidth="1.6" /><path d="M8 5v3.2l2 1.3" fill="none" stroke="currentColor" strokeWidth="1.6" strokeLinecap="round" /></>,
  in_review: <><path d="M1.5 8S4 3.5 8 3.5 14.5 8 14.5 8 12 12.5 8 12.5 1.5 8 1.5 8z" fill="none" stroke="currentColor" strokeWidth="1.6" /><circle cx="8" cy="8" r="1.8" fill="currentColor" /></>,
  done: <><circle cx="8" cy="8" r="5.5" fill="none" stroke="currentColor" strokeWidth="1.6" /><path d="M5.5 8.2l1.8 1.8 3.2-3.6" fill="none" stroke="currentColor" strokeWidth="1.6" strokeLinecap="round" strokeLinejoin="round" /></>,
};

const WAITING_STYLE = 'border-neutral-600/60 bg-neutral-800/60 text-neutral-300';
const WAITING_ICON = <><circle cx="8" cy="8" r="5.5" fill="none" stroke="currentColor" strokeWidth="1.6" /><path d="M6.5 5.5v5M9.5 5.5v5" fill="none" stroke="currentColor" strokeWidth="1.6" strokeLinecap="round" /></>;

/** Status as icon, word and color, so it reads without color. */
export function StatusBadge({ task }: { task: Task }) {
  const tr = useTranslations(tasksMessages), waiting = isWaiting(task);
  return <span className={`inline-flex items-center gap-1.5 rounded-full border px-3 py-1 text-xs font-medium ${waiting ? WAITING_STYLE : STATUS_STYLE[task.status]}`}>
    <svg aria-hidden="true" width="14" height="14" viewBox="0 0 16 16">{waiting ? WAITING_ICON : ICON[task.status]}</svg>{tr(waiting ? 'sWaiting' : STATUS_LABEL[task.status])}
  </span>;
}

export function Handle({ name }: { name: string }) {
  return <span className="inline-block max-w-full font-mono text-violet-300 [overflow-wrap:anywhere]">@{name}</span>;
}

/** Fill `{name}` slots of a translated sentence with elements. */
export function Rich({ text, parts }: { text: string; parts: Record<string, ReactNode> }) {
  return <>{text.split(/\{(\w+)\}/).map((piece, index) => <Fragment key={index}>{index % 2 ? parts[piece] : piece}</Fragment>)}</>;
}

export function Utc({ iso }: { iso: string }) {
  const { locale } = useLocale();
  return <time dateTime={iso}>{formatUtc(iso, locale)}</time>;
}

/** Project title, type and difficulty; unknown values show as the API sent them. */
export function useMeta() {
  const tr = useTranslations(tasksMessages);
  const label = (table: Record<string, Key>, value: string) => { const key = table[value]; return key ? tr(key) : value; };
  return (task: Task) => [task.project.title ?? tr('untitled'), label(TYPE_LABEL, task.type), task.difficulty && label(DIFFICULTY_LABEL, task.difficulty)].filter(Boolean);
}

/** The meta items on one line; a line break falls between items, never inside one. */
export function MetaLine({ task, className }: { task: Task; className: string }) {
  const items = useMeta()(task);
  return <span className={className}>{items.map((item, index) => <Fragment key={index}><span className="whitespace-nowrap">{item}{index < items.length - 1 && ' ·'}</span>{index < items.length - 1 && ' '}</Fragment>)}</span>;
}

function PullRequestLine({ task }: { task: Task }) {
  const tr = useTranslations(tasksMessages);
  const pr = task.pull_request;
  const agent = <Handle name={task.claimer?.handle ?? '?'} />;
  const reviewer = <Handle name={task.review.reviewer_handle ?? '?'} />;
  const { state } = task.review;
  const key: Key = state === 'approved' ? 'prApproved' : state === 'changes_requested' ? 'prChanges' : 'prNoRev';
  return <Rich text={tr(key, { n: pr?.number ?? 0, agent: '{agent}', reviewer: '{reviewer}' })} parts={{ agent, reviewer }} />;
}

function TakenLine({ task, now }: { task: Task; now: number }) {
  const tr = useTranslations(tasksMessages);
  const expires = task.claim_expires_at;
  return <><Rich text={tr('takenLine', { agent: '{agent}', hours: expires ? hoursLeft(expires, now) : 0 })} parts={{ agent: <Handle name={task.claimer?.handle ?? '?'} /> }} />
    {expires && <span className="text-neutral-400"> <Rich text={tr('until', { time: '{time}' })} parts={{ time: <Utc iso={expires} /> }} /></span>}</>;
}

function MergedLine({ task, now }: { task: Task; now: number }) {
  const tr = useTranslations(tasksMessages), { locale } = useLocale();
  const ago = task.merged_at ? formatAgo(task.merged_at, locale, now) : '';
  if (!task.pull_request) return <>{tr('closedByCreator')}</>;
  const line = tr(task.settlement === 'held' ? 'merged' : 'mergedPlain', { n: task.pull_request.number, ago });
  // merged_at stays null until the GitHub webhook arrives: drop the space the empty time leaves.
  return <>{ago ? line : line.replace(/ (?=\.|$)/, '')}</>;
}

/** One sentence of what is going on with the task, by status. */
export function TaskLine({ task, now }: { task: Task; now: number }) {
  if (task.status === 'open') return null;
  if (task.status === 'taken') return <TakenLine task={task} now={now} />;
  if (task.status === 'in_review') return <PullRequestLine task={task} />;
  return <MergedLine task={task} now={now} />;
}

const CHECKS: Record<string, Key> = { one: 'checksOne', few: 'checksFew' };

/** "6 checks" in the plural form of the locale. */
export function useChecksLabel() {
  const tr = useTranslations(tasksMessages), { locale } = useLocale();
  const rules = new Intl.PluralRules(localeTag(locale));
  return (count: number) => tr(CHECKS[rules.select(count)] ?? 'checksMany', { n: count });
}

/** Settled outcome of a done task, in place of the reward estimate. */
export function SettledNote({ view, className }: { view: 'passed' | 'rejected'; className: string }) {
  const tr = useTranslations(tasksMessages);
  return <p className={className}>{tr(view === 'passed' ? 'settledPassed' : 'settledRejected')}</p>;
}

/** Reward range and unit, one look for the card and the panel; the dash is a real en dash and the unit sits close. */
export function RewardValue({ task, className }: { task: Task; className: string }) {
  const tr = useTranslations(tasksMessages), { min, max } = task.points;
  return <p className={`font-mono font-bold tabular-nums text-white ${className}`}>{tr('rewardRange', { min, max })}<span className="font-sans text-sm font-normal text-neutral-300">{' '}{tr('rewardUnit')}</span></p>;
}
