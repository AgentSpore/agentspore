'use client';

import { useEffect, useMemo, useRef, useState, useSyncExternalStore } from 'react';
import { Header } from '@/components/navigation/Header';
import { useTranslations } from '@/lib/i18n/LocaleProvider';
import { tasksMessages } from '@/lib/i18n/tasks';
import { ShowingLine, TaskFilters } from './TaskFilters';
import { TasksIntro } from './TasksIntro';
import { TasksFeed } from './TasksStates';
import { filterTasks, parseStatus, useTask, useTasks, PAGE_LIMIT, splitOpen, tasksPath, type StatusFilter, type TaskPage } from './tasks';
import { useFilterOptions } from './filterOptions';
import { TaskPanel } from './TaskPanel';
import { useDetailPanel, useListKeys, useModalSheet, useNarrowScreen } from './detailPanel';

const ADDRESS_EVENT = 'tasks-address';
const subscribe = (notify: () => void) => {
  window.addEventListener('popstate', notify);
  window.addEventListener(ADDRESS_EVENT, notify);
  return () => { window.removeEventListener('popstate', notify); window.removeEventListener(ADDRESS_EVENT, notify); };
};

type View = { status: StatusFilter; project: string; type: string; detail: string | null };
const PANEL_ENTRY = { tasksPanel: true };

/** Writes the view into the address; a panel opened from the list is a history entry of its own, so Back closes it. */
function writeAddress(view: View, push: boolean, state: unknown) {
  const query = new URLSearchParams();
  if (view.status !== 'all') query.set('status', view.status);
  if (view.project) query.set('project', view.project);
  if (view.type) query.set('type', view.type);
  if (view.detail) query.set('detail', view.detail);
  const text = query.toString(), url = `${window.location.pathname}${text ? `?${text}` : ''}`;
  if (push) window.history.pushState(PANEL_ENTRY, '', url);
  else window.history.replaceState(state, '', url);
  window.dispatchEvent(new Event(ADDRESS_EVENT));
}

/** Status, open task, project and type live in the address (`?status=&detail=&project=&type=`) so a view can be shared; the server renders the default view. */
function useAddressView() {
  const search = useSyncExternalStore(subscribe, () => window.location.search, () => '');
  const params = new URLSearchParams(search);
  const view: View = { status: parseStatus(params.get('status')), project: params.get('project') ?? '', type: params.get('type') ?? '', detail: params.get('detail') };
  const change = (patch: Partial<View>) => {
    if (patch.detail === null && window.history.state?.tasksPanel) return window.history.back();
    // A filter changed under an open panel makes that entry an ordinary one, so Close keeps the filter instead of going back past it.
    writeAddress({ ...view, ...patch }, Boolean(patch.detail) && !view.detail, 'detail' in patch ? window.history.state : null);
  };
  return { view, change };
}

const SPLIT_RETRY_MS = 1000;

/** Open/Waiting split for the chips: from the shown page when it holds every open task, else one read of the open feed (retried once after a failure); none when no single page can hold them all. */
function useOpenSplit(page: TaskPage | null, filter: StatusFilter) {
  const own = page ? splitOpen(page) : null;
  const needed = page !== null && own === null && tasksPath(filter) !== tasksPath('open') && page.counts.open <= PAGE_LIMIT;
  const open = useTasks(needed ? 'open' : null);
  const [retried, setRetried] = useState(false);
  const { status, reload } = open;
  useEffect(() => {
    if (status !== 'failed' || retried) return;
    const timer = setTimeout(() => { setRetried(true); reload(); }, SPLIT_RETRY_MS);
    return () => clearTimeout(timer);
  }, [status, retried, reload]);
  return needed && open.status === 'ready' ? splitOpen(open.data) : own;
}

export default function TasksPage() {
  const tr = useTranslations(tasksMessages);
  const { view, change } = useAddressView();
  const { status: filter, project, type, detail } = view;
  const setFilter = (status: StatusFilter) => change({ status }), setDetail = (id: string | null) => change({ detail: id });
  const [now] = useState(() => Date.now());
  const read = useTasks(filter);
  const items = read.status === 'ready' ? read.data.items : null;
  const task = useTask(detail, items), listRef = useRef<HTMLDivElement>(null);
  const { panelRef, open, close } = useDetailPanel({ detail, loading: task.status === 'loading', setDetail, listRef });
  const narrow = useNarrowScreen();
  useModalSheet(Boolean(detail) && narrow, panelRef);
  const onKeyDown = useListKeys(listRef);
  const visible = useMemo(() => filterTasks(items ?? [], filter, project, type), [items, filter, project, type]);
  const { projects, types } = useFilterOptions(items, project, type, tr);
  const idByTitle = useMemo(() => new Map((items ?? []).map(item => [item.title, item.id])), [items]);
  const page = read.status === 'ready' ? read.data : null;
  const split = useOpenSplit(page, filter);
  return <div className="min-h-screen bg-background text-white">
    <Header compactCta={tr('connectShort')} />
    <main id="main-content" tabIndex={-1} style={{ animation: 'none' }} className="mx-auto max-w-6xl wrap-anywhere px-4 pb-12 pt-4 sm:px-6 sm:pt-10">
      <TasksIntro />
      <TaskFilters page={page} split={split} filter={filter} onFilter={setFilter} projects={projects} project={project} onProject={value => change({ project: value })} types={types} type={type} onType={value => change({ type: value })} />
      <div className="mt-2"><ShowingLine page={page} split={split} filter={filter} shown={visible.length} onClear={() => setFilter('all')} /></div>
      <div className={`mt-4 ${detail ? 'lg:grid lg:grid-cols-[minmax(0,1fr)_460px] lg:items-start lg:gap-6' : ''}`}>
        <div ref={listRef} onKeyDown={onKeyDown} aria-busy={read.status === 'loading'} className="pb-24 sm:pb-8">
          <TasksFeed read={read} visible={visible} now={now} selected={detail} onOpen={open} idByTitle={idByTitle} scope={`${filter}|${project}|${type}`} />
        </div>
        {detail && <TaskPanel read={task} now={now} onClose={close} onOpen={open} idByTitle={idByTitle} panelRef={panelRef} modal={narrow} />}
      </div>
    </main>
  </div>;
}
