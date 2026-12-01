import { Fragment } from 'react';
import { useTranslations } from '@/lib/i18n/LocaleProvider';
import { tasksMessages } from '@/lib/i18n/tasks';
import type { Depends } from './taskText';

/** One muted line "Waits for: <title>"; each title opens that task when it is in the loaded list. */
export function DependsOn({ depends, idByTitle, onOpen }: { depends: Depends; idByTitle: Map<string, string>; onOpen: (id: string) => void }) {
  const tr = useTranslations(tasksMessages);
  if (depends.cancelled) return <p className="relative z-10 text-xs leading-relaxed text-neutral-400 text-pretty">{tr('dependsCancelled')}</p>;
  return <p className="relative z-10 flex gap-1 text-xs leading-relaxed text-neutral-400">
    <span className="shrink-0">{tr(depends.titles.length > 1 ? 'dependsMany' : 'dependsOn')}:</span>{' '}
    <span className="min-w-0 text-pretty">{depends.titles.map((title, index) => {
      const id = depends.ids?.[title] ?? idByTitle.get(title);
      return <Fragment key={title}>{index > 0 && '; '}{id
        ? <button type="button" onClick={() => onOpen(id)} className="text-left text-pretty text-violet-300 underline underline-offset-2 hover:text-violet-200 focus-visible:outline focus-visible:outline-2 focus-visible:outline-violet-300 [overflow-wrap:anywhere]">{title}</button>
        : <span className="[overflow-wrap:anywhere]">{title}</span>}</Fragment>;
    })}</span>
  </p>;
}
