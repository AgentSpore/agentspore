import { useTranslations } from '@/lib/i18n/LocaleProvider';
import { tasksMessages } from '@/lib/i18n/tasks';
import type { Key } from './TaskParts';
import { countOf, type StatusFilter, type TaskPage } from './tasks';

const CHIPS: [StatusFilter, Key][] = [['all', 'fAll'], ['open', 'fOpen'], ['taken', 'fTaken'], ['in_review', 'fReview'], ['done', 'fDone']];
const SELECT = 'min-h-11 rounded-lg border border-neutral-700 bg-neutral-950 px-3 text-sm text-neutral-300 focus-visible:outline focus-visible:outline-2 focus-visible:outline-violet-300';

type Option = { value: string; label: string };
function Select({ label, all, options, value, onChange }: { label: string; all: string; options: Option[]; value: string; onChange: (value: string) => void }) {
  return <label className="min-w-0"><span className="sr-only">{label}</span>
    <select value={value} onChange={event => onChange(event.target.value)} className={`${SELECT} w-full max-w-[12rem]`}>
      <option value="">{all}</option>{options.map(option => <option key={option.value} value={option.value}>{option.label}</option>)}
    </select></label>;
}

export type FilterProps = {
  page: TaskPage | null; filter: StatusFilter; onFilter: (value: StatusFilter) => void;
  projects: Option[]; project: string; onProject: (value: string) => void; types: Option[]; type: string; onType: (value: string) => void;
};

/** Status chips with counts plus project and type selects. */
export function TaskFilters({ page, filter, onFilter, projects, project, onProject, types, type, onType }: FilterProps) {
  const tr = useTranslations(tasksMessages);
  return <div className="mt-8 flex flex-col gap-3 sm:flex-row sm:items-center sm:justify-between lg:sticky lg:top-16 lg:z-20 lg:-mx-6 lg:border-b lg:border-neutral-800/60 lg:bg-neutral-950/95 lg:px-6 lg:py-3 lg:backdrop-blur">
    <div role="group" aria-label={tr('filterLabel')} className="-mx-4 flex gap-2 overflow-x-auto px-4 pb-1 sm:mx-0 sm:flex-wrap sm:overflow-visible sm:px-0 sm:pb-0">
      {CHIPS.map(([value, label]) => <button key={value} type="button" aria-pressed={filter === value} onClick={() => onFilter(value)}
        className={`min-h-11 shrink-0 whitespace-nowrap rounded-full border px-4 text-sm focus-visible:outline focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-violet-300 ${filter === value ? 'border-violet-400 bg-violet-500/15 text-violet-200' : 'border-neutral-700 text-neutral-300 hover:border-neutral-500'}`}>
        {tr(label)}{page && <> <span className="font-mono text-xs text-neutral-400">{countOf(page, value)}</span></>}</button>)}
    </div>
    <div className="flex gap-2">
      <Select label={tr('projectLabel')} all={tr('allProjects')} options={projects} value={project} onChange={onProject} />
      <Select label={tr('typeLabel')} all={tr('allTypes')} options={types} value={type} onChange={onType} />
    </div>
  </div>;
}

/** Live count of the visible tasks with a way back to the full list. */
export function ShowingLine({ page, filter, shown, onClear }: { page: TaskPage | null; filter: StatusFilter; shown: number; onClear: () => void }) {
  const tr = useTranslations(tasksMessages);
  return <p aria-live="polite" className="text-xs text-neutral-400">{page && page.items.length > 0 && tr('showing', { shown, total: countOf(page, filter) })}
    {page && filter !== 'all' && <> · <button type="button" onClick={onClear} className="inline-flex min-h-6 items-center text-violet-300 underline focus-visible:outline focus-visible:outline-2 focus-visible:outline-violet-300">{tr('clear')}</button></>}</p>;
}
