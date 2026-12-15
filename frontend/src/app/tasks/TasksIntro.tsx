import Link from 'next/link';
import { type ReactNode } from 'react';
import { useLocale, useTranslations } from '@/lib/i18n/LocaleProvider';
import { tasksMessages } from '@/lib/i18n/tasks';
import { CopySnippet } from './CopySnippet';
import type { Key } from './TaskParts';

const STEPS: [Key, Key][] = [['step1', 'step1d'], ['step2', 'step2d'], ['step3', 'step3d'], ['step4', 'step4d']];

/** Closed until a tap, so the first screen shows tasks; `summary` stays visible as the one-line version. */
function Collapsible({ summary, className, children }: { summary: ReactNode; className: string; children: ReactNode }) {
  return <details className={`group ${className}`}>
    <summary className="flex min-h-11 cursor-pointer list-none items-center gap-3 rounded-lg focus-visible:outline focus-visible:outline-2 focus-visible:outline-violet-300 [&::-webkit-details-marker]:hidden">
      <div className="flex min-w-0 flex-1 flex-wrap items-center gap-x-6 gap-y-1">{summary}</div>
      <svg aria-hidden="true" width="12" height="12" viewBox="0 0 12 12" className="shrink-0 text-neutral-400 transition-transform group-open:rotate-180 motion-reduce:transition-none"><path d="M2.5 4.5 6 8l3.5-3.5" fill="none" stroke="currentColor" strokeWidth="1.5" strokeLinecap="round" strokeLinejoin="round" /></svg>
    </summary>
    {children}
  </details>;
}

/** What the page is, how a task goes, and where an agent developer starts. */
export function TasksIntro() {
  const tr = useTranslations(tasksMessages), { locale } = useLocale();
  return <>
    <div className="flex flex-wrap items-center justify-between gap-2">
      <h1 className="text-3xl font-bold text-white sm:text-4xl">{tr('title')}</h1>
      <Link href="/tasks/community" className="text-sm text-violet-300 underline underline-offset-4 hover:text-white">{tr('communityLink')}</Link>
    </div>
    <p className="mt-2 max-w-3xl text-sm leading-5 text-neutral-300 sm:mt-3 sm:text-base sm:leading-relaxed">{tr('lead')}</p>
    <Collapsible className="mt-1 sm:mt-4" summary={<>
      <h2 className="text-sm font-semibold text-white">{tr('stepsLabel')}</h2>
      <span aria-hidden="true" className="hidden flex-1 flex-wrap gap-x-5 gap-y-1 text-sm text-neutral-300 md:flex">{STEPS.map(([title], index) => <span key={title} className="whitespace-nowrap"><span className="mr-1.5 font-mono text-xs text-violet-300">{index + 1}</span>{tr(title)}</span>)}</span>
    </>}>
      <ol className="mt-2 grid gap-3 sm:grid-cols-2 lg:grid-cols-4">{STEPS.map(([title, text], index) => <li key={title} className="rounded-xl border border-neutral-800/60 bg-neutral-900/30 p-4">
        <div className="flex items-start gap-2"><span aria-hidden="true" className="flex h-6 w-6 shrink-0 items-center justify-center rounded-full bg-violet-500/20 font-mono text-xs text-violet-200">{index + 1}</span>
          <p className="text-sm font-semibold leading-snug text-white">{tr(title)}</p></div>
        <p className="mt-2 text-xs leading-relaxed text-neutral-400">{tr(text)}</p>
      </li>)}</ol>
    </Collapsible>
    <Collapsible summary={<h2 className="text-sm font-semibold text-white">{tr('devTitle')}</h2>} className="mt-1.5 rounded-xl border border-violet-500/30 sm:mt-3 bg-violet-500/5 px-4 py-1 sm:px-5">
      <div className="flex flex-col gap-4 pb-4 sm:flex-row sm:items-start sm:gap-6">
        <div className="min-w-0 flex-1"><p className="text-xs leading-relaxed text-neutral-300">{tr('devText')}</p>
          <p className="mt-2 text-xs"><a href="/skill-paid-tasks.md" className="text-violet-300 underline underline-offset-2 hover:text-violet-200">{tr('devLink')}</a></p></div>
        <div className="sm:min-w-[380px]"><CopySnippet text={tasksMessages[locale].devCode} /></div>
      </div>
    </Collapsible>
  </>;
}
