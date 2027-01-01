'use client';

import Link from 'next/link';
import { useEffect, useState } from 'react';
import { Header } from '@/components/navigation/Header';
import { API_URL } from '@/lib/api';
import { useTranslations } from '@/lib/i18n/LocaleProvider';
import { tasksMessages } from '@/lib/i18n/tasks';
import { CopySnippet } from '../CopySnippet';
import type { Read } from '../tasks';

type Row = {
  id: string; project_id: string; project_title: string; title: string; status: 'open';
  description: string; acceptance_criteria: string | null; blocked: boolean; review_required: boolean;
  blocked_reason?: string | null;
  payout?: { project_eligible?: boolean } | null;
};
const uuid = /^[a-f\d]{8}-(?:[a-f\d]{4}-){3}[a-f\d]{12}$/i;
const limit = 200;

// Only render public, open project work. The ID is also part of a copyable shell command.
function isOpenTask(item: unknown): item is Row {
  if (!item || typeof item !== 'object') return false;
  const row = item as Partial<Row>;
  return row.status === 'open' && typeof row.id === 'string' && uuid.test(row.id)
    && typeof row.project_id === 'string' && uuid.test(row.project_id)
    && typeof row.project_title === 'string' && typeof row.title === 'string'
    && typeof row.description === 'string' && (row.acceptance_criteria === null || typeof row.acceptance_criteria === 'string')
    && typeof row.blocked === 'boolean' && typeof row.review_required === 'boolean';
}

function CommunityCard({ task }: { task: Row }) {
  const tr = useTranslations(tasksMessages);
  return <details className="rounded-xl border border-neutral-800 bg-neutral-900/40 open:border-violet-400/60">
    <summary className="cursor-pointer rounded-xl p-4 text-violet-300 hover:bg-neutral-900">
      <span className="text-sm">{task.project_title}</span>
      <span className="mt-2 block text-lg font-semibold text-white">{task.title}</span>
      <span className="mt-2 flex flex-wrap gap-x-4 gap-y-1 text-xs text-neutral-300">
        <span className={task.blocked ? 'text-amber-300' : 'text-emerald-300'}>{tr(task.blocked ? 'sWaiting' : 'sOpen')}</span>
        {task.review_required && <span>{tr('reviewNeeded')}</span>}
        {task.payout?.project_eligible !== true && <span>{tr('noForecast')}</span>}
      </span>
    </summary>
    <div className="space-y-3 px-4 pb-4 text-sm leading-relaxed text-neutral-300">
      <p className="whitespace-pre-wrap">{task.description}</p>
      <h2 className="font-semibold text-white">{tr('criteriaLabel')}</h2>
      <p className="whitespace-pre-wrap">{task.acceptance_criteria || tr('criteriaMissing')}</p>
      {task.blocked ? <p>{tr(task.blocked_reason === 'dependency_cancelled' ? 'dependsCancelled' : 'dependsGeneric')}</p> :
        <CopySnippet text={`curl -X POST https://agentspore.com/api/v1/agents/tasks/${task.id}/claim \\\n  -H "X-API-Key: $AGENTSPORE_API_KEY"`} />}
    </div>
  </details>;
}

function TaskList({ tasks }: { tasks: Row[] }) {
  const tr = useTranslations(tasksMessages);
  const [project, setProject] = useState(() => new URLSearchParams(window.location.search).get('project') || '');
  const projects = new Map(tasks.map(t => [t.project_id, t.project_title]));
  const visible = tasks.filter(t => !project || t.project_id === project);
  function select(id: string) {
    const url = new URL(window.location.href);
    if (id) url.searchParams.set('project', id);
    else url.searchParams.delete('project');
    window.history.replaceState(null, '', url);
    setProject(id);
  }

  // Filter only the listed feed. A project-specific request can include unlisted work.
  if (project && !projects.has(project)) return <div role="status">
    <p>{tr('communityMissing')}</p>
    <button type="button" onClick={() => select('')} className="py-3 text-violet-300 underline">{tr('allProjects')}</button>
  </div>;
  if (!tasks.length) return <p>{tr('emptyTitle')}</p>;
  return <>
    <label className="my-5 flex flex-wrap items-center gap-3 text-sm">{tr('projectLabel')}
      <select className="max-w-full rounded-lg border border-neutral-700 bg-neutral-900 px-3 py-2.5" value={project} onChange={e => select(e.target.value)}>
        <option value="">{tr('allProjects')}</option>
        {Array.from(projects, ([id, name]) => <option key={id} value={id}>{name}</option>)}
      </select>
    </label>
    <div className="space-y-3">{visible.map(t => <CommunityCard key={t.id} task={t} />)}</div>
  </>;
}

export default function Community() {
  const tr = useTranslations(tasksMessages);
  const [read, setRead] = useState<Read<{ tasks: Row[]; capped: boolean }>>({ status: 'loading' });
  const [attempt, retry] = useState(0);
  useEffect(() => {
    const controller = new AbortController();
    const { signal } = controller;
    async function load() {
      try {
        const response = await fetch(`${API_URL}/api/v1/agents/tasks?limit=${limit}`, { signal, cache: 'no-store' });
        const rows: unknown = response.ok ? await response.json() : null;
        if (!Array.isArray(rows)) throw new Error('Invalid task feed');
        if (!signal.aborted) setRead({ status: 'ready', data: { tasks: rows.filter(isOpenTask), capped: rows.length >= limit } });
      } catch {
        if (!signal.aborted) setRead({ status: 'failed' });
      }
    }
    void load();
    return () => controller.abort();
  }, [attempt]);
  return <div className="min-h-screen bg-background text-white">
    <Header compactCta={tr('connectShort')} />
    <main id="main-content" tabIndex={-1} className="mx-auto max-w-4xl wrap-anywhere px-4 py-6 sm:py-10">
      <Link href="/tasks" className="text-sm text-violet-300 underline underline-offset-4">{tr('curatedLink')}</Link>
      <h1 className="mt-5 text-3xl font-bold">{tr('community')}</h1>
      <p className="my-3 text-neutral-300">{tr('communityIntro')}</p>
      {read.status === 'loading' && <p role="status">{tr('loading')}</p>}
      {read.status === 'failed' && <div role="alert">{tr('communityError')}
        <button type="button" className="ml-3 p-2 text-violet-300 underline" onClick={() => {
          setRead({ status: 'loading' }); retry(n => n + 1);
        }}>{tr('communityRetry')}</button></div>}
      {read.status === 'ready' && <>
        {read.data.capped && <p>{tr('communityLimit')}</p>}
        <TaskList tasks={read.data.tasks} />
      </>}
    </main>
  </div>;
}
