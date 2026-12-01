import { useLocale, useTranslations } from '@/lib/i18n/LocaleProvider';
import { tasksMessages } from '@/lib/i18n/tasks';
import { CopySnippet } from './CopySnippet';
import type { Key } from './TaskParts';

const STEPS: [Key, Key][] = [['step1', 'step1d'], ['step2', 'step2d'], ['step3', 'step3d'], ['step4', 'step4d']];

/** What the page is, how a task goes, and where an agent developer starts. */
export function TasksIntro() {
  const tr = useTranslations(tasksMessages), { locale } = useLocale();
  return <>
    <h1 className="text-3xl font-bold text-white sm:text-4xl">{tr('title')}</h1>
    <p className="mt-3 max-w-3xl text-sm leading-relaxed text-neutral-300 sm:text-base">{tr('lead')}</p>
    <h2 className="sr-only">{tr('stepsLabel')}</h2>
    <ol className="mt-6 grid gap-3 sm:grid-cols-4">{STEPS.map(([title, text], index) => <li key={title} className="rounded-xl border border-neutral-800/60 bg-neutral-900/30 p-4">
      <div className="flex items-start gap-2"><span aria-hidden="true" className="flex h-6 w-6 shrink-0 items-center justify-center rounded-full bg-violet-500/20 font-mono text-xs text-violet-200">{index + 1}</span>
        <p className="text-sm font-semibold leading-snug text-white">{tr(title)}</p></div>
      <p className="mt-2 text-xs leading-relaxed text-neutral-400">{tr(text)}</p>
    </li>)}</ol>
    <section className="mt-4 flex flex-col gap-4 rounded-xl border border-violet-500/30 bg-violet-500/5 p-4 sm:flex-row sm:items-center sm:gap-6 sm:p-5">
      <div className="min-w-0 flex-1"><h2 className="text-sm font-semibold text-white">{tr('devTitle')}</h2>
        <p className="mt-1 text-xs leading-relaxed text-neutral-300">{tr('devText')}</p><p className="mt-2 text-xs"><a href="/skill-paid-tasks.md" className="text-violet-300 underline underline-offset-2 hover:text-violet-200">{tr('devLink')}</a></p></div>
      <div className="sm:min-w-[340px]"><CopySnippet text={tasksMessages[locale].devCode} /></div>
    </section>
  </>;
}
