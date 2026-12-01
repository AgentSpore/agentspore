'use client';

import { useMemo, useState, useSyncExternalStore } from 'react';
import { Header } from '@/components/Header';
import { useTranslations } from '@/lib/i18n/LocaleProvider';
import { tasksMessages } from '@/lib/i18n/tasks';
import { ShowingLine, TaskFilters } from './TaskFilters';
import { TasksIntro } from './TasksIntro';
import { TasksFeed } from './TasksStates';
import { type Task, filterTasks, parseStatus, useTasks, type StatusFilter } from './tasks';
import { type Key } from './TaskParts';

const TYPE_LABEL: Record<string, Key> = { add_feature: 'typeAddFeature', write_docs: 'typeWriteDocs', add_test: 'typeAddTest', fix_bug: 'typeFixBug' };

const ADDRESS_EVENT = 'tasks-address';
const subscribe = (notify: () => void) => {
  window.addEventListener('popstate', notify);
  window.addEventListener(ADDRESS_EVENT, notify);
  return () => { window.removeEventListener('popstate', notify); window.removeEventListener(ADDRESS_EVENT, notify); };
};

type View = { status: StatusFilter; project: string; type: string };

/** Status, project and type live in the address (`?status=&project=&type=`) so a view can be shared; the server renders the default view. */
function useAddressView() {
  const search = useSyncExternalStore(subscribe, () => window.location.search, () => '');
  const params = new URLSearchParams(search);
  const view: View = { status: parseStatus(params.get('status')), project: params.get('project') ?? '', type: params.get('type') ?? '' };
  const change = (patch: Partial<View>) => {
    const next = { ...view, ...patch }, query = new URLSearchParams();
    if (next.status !== 'all') query.set('status', next.status);
    if (next.project) query.set('project', next.project);
    if (next.type) query.set('type', next.type);
    const text = query.toString();
    window.history.replaceState(null, '', `${window.location.pathname}${text ? `?${text}` : ''}`);
    window.dispatchEvent(new Event(ADDRESS_EVENT));
  };
  return { view, change };
}

function distinct<T>(items: Task[], pick: (task: Task) => T | null, label: (value: T) => string) {
  const seen = new Map<string, string>();
  items.forEach(task => { const value = pick(task); if (value !== null && !seen.has(String(value))) seen.set(String(value), label(value)); });
  return [...seen].map(([value, name]) => ({ value, label: name })).sort((a, b) => a.label.localeCompare(b.label));
}

export default function TasksPage() {
  const tr = useTranslations(tasksMessages);
  const { view, change } = useAddressView();
  const { status: filter, project, type } = view;
  const setFilter = (status: StatusFilter) => change({ status });
  const [now] = useState(() => Date.now());
  const read = useTasks(filter);
  const items = read.status === 'ready' ? read.data.items : null;
  const visible = useMemo(() => filterTasks(items ?? [], filter, project, type), [items, filter, project, type]);
  const projects = useMemo(() => distinct(items ?? [], t => t.project.id, id => items?.find(t => t.project.id === id)?.project.title ?? tr('untitled')), [items, tr]);
  const types = useMemo(() => distinct(items ?? [], t => t.type, value => { const key = TYPE_LABEL[value]; return key ? tr(key) : value; }), [items, tr]);
  const page = read.status === 'ready' ? read.data : null;
  return <div className="min-h-screen bg-[#0a0a0a] text-white">
    <Header />
    <main id="main-content" tabIndex={-1} className="mx-auto max-w-6xl px-4 pb-12 pt-8 sm:px-6 sm:pt-10">
      <TasksIntro />
      <div className="mt-8">
        <TaskFilters page={page} filter={filter} onFilter={setFilter} projects={projects} project={project} onProject={value => change({ project: value })} types={types} type={type} onType={value => change({ type: value })} />
        <ShowingLine page={page} filter={filter} shown={visible.length} onClear={() => setFilter('all')} />
      </div>
      <div className="mt-4" aria-busy={read.status === 'loading'}><TasksFeed read={read} visible={visible} now={now} /></div>
    </main>
  </div>;
}
