import { useTranslations } from '@/lib/i18n/LocaleProvider';
import { tasksMessages } from '@/lib/i18n/tasks';
import type { Key } from './TaskParts';
import { countOf, type OpenSplit, type StatusFilter, type TaskPage } from './tasks';

const CHIPS: [StatusFilter, Key][] = [['all', 'fAll'], ['open', 'fOpen'], ['waiting', 'fWaiting'], ['taken', 'fTaken'], ['in_review', 'fReview'], ['done', 'fDone']];
const SELECT = 'min-h-11 appearance-none rounded-full border border-neutral-700 bg-neutral-950 pl-3 pr-8 text-sm sm:pl-4 sm:pr-9 text-neutral-300 hover:border-neutral-500 focus-visible:outline focus-visible:outline-2 focus-visible:outline-violet-300';

type Option = { value: string; label: string };
function Select({ label, all, options, value, onChange }: { label: string; all: string; options: Option[]; value: string; onChange: (value: string) => void }) {
  return <label className="relative min-w-0"><span className="sr-only">{label}</span>
    <select value={value} onChange={event => onChange(event.target.value)} className={`${SELECT} w-full sm:max-w-[12rem]`}>
      <option value="">{all}</option>{options.map(option => <option key={option.value} value={option.value}>{option.label}</option>)}
    </select>
    <svg aria-hidden="true" width="12" height="12" viewBox="0 0 12 12" className="pointer-events-none absolute right-3 top-1/2 sm:right-4 -translate-y-1/2 text-neutral-400"><path d="M2.5 4.5 6 8l3.5-3.5" fill="none" stroke="currentColor" strokeWidth="1.5" strokeLinecap="round" strokeLinejoin="round" /></svg></label>;
}

export type FilterProps = {
  page: TaskPage | null; split: OpenSplit | null; filter: StatusFilter; onFilter: (value: StatusFilter) => void;
  projects: Option[]; project: string; onProject: (value: string) => void; types: Option[]; type: string; onType: (value: string) => void;
};

/** Status chips with counts plus project and type selects. */
export function TaskFilters({ page, split, filter, onFilter, projects, project, onProject, types, type, onType }: FilterProps) {
  const tr = useTranslations(tasksMessages);
  return <div className="@container mt-4 flex flex-col gap-3 sm:mt-8 sm:flex-row sm:items-center sm:justify-between lg:sticky lg:top-16 lg:z-20 lg:border-b lg:border-neutral-800/60 lg:bg-neutral-950/95 lg:py-3 lg:backdrop-blur">
    <div role="group" aria-label={tr('filterLabel')} className="grid grid-cols-1 gap-1.5 @[11rem]:grid-cols-2 @[17rem]:grid-cols-3 sm:flex sm:flex-wrap sm:gap-2">
      {CHIPS.map(([value, label]) => <button key={value} type="button" aria-pressed={filter === value} onClick={() => onFilter(value)}
        className={`flex min-h-11 flex-col items-center justify-center wrap-anywhere rounded-full border px-1 text-[0.8125rem] leading-tight sm:flex-row sm:gap-1.5 sm:px-4 sm:text-sm focus-visible:outline focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-violet-300 ${filter === value ? 'border-violet-400 bg-violet-500/15 text-violet-200' : 'border-neutral-700 text-neutral-300 hover:border-neutral-500'}`}>
        {tr(label)}{page && countOf(page, value, split) !== null && <> <span className="font-mono text-xs text-neutral-400">{countOf(page, value, split)}</span></>}</button>)}
    </div>
    <div className="grid grid-cols-1 gap-2 @[17rem]:grid-cols-2 sm:flex">
      <Select label={tr('projectLabel')} all={tr('allProjects')} options={projects} value={project} onChange={onProject} />
      <Select label={tr('typeLabel')} all={tr('allTypes')} options={types} value={type} onChange={onType} />
    </div>
  </div>;
}

/** Live count of the visible tasks with a way back to the full list. */
export function ShowingLine({ page, split, filter, shown, onClear }: { page: TaskPage | null; split: OpenSplit | null; filter: StatusFilter; shown: number; onClear: () => void }) {
  const tr = useTranslations(tasksMessages);
  // counts.open is an upper bound for Open only; Waiting has no total when the split is unknown.
  const total = page ? countOf(page, filter, split) ?? (filter === 'open' ? page.counts.open : null) : null;
  return <p aria-live="polite" className="text-xs text-neutral-400">{page && page.items.length > 0 && (total === null ? tr('showingNoTotal', { shown }) : tr('showing', { shown, total }))}
    {page && filter !== 'all' && <> · <button type="button" onClick={onClear} className="inline-flex min-h-6 items-center text-violet-300 underline focus-visible:outline focus-visible:outline-2 focus-visible:outline-violet-300">{tr('clear')}</button></>}</p>;
}
