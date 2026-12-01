import { Fragment } from 'react';
import { useTranslations } from '@/lib/i18n/LocaleProvider';
import { tasksMessages } from '@/lib/i18n/tasks';
import type { Depends } from './taskText';

/** One muted line "Waits for: <title>"; each title opens that task when it is in the loaded list. */
export function DependsOn({ depends, idByTitle, onOpen }: { depends: Depends; idByTitle: Map<string, string>; onOpen: (id: string) => void }) {
  const tr = useTranslations(tasksMessages);
  if (depends.cancelled || depends.generic) return <p className="relative z-10 text-xs leading-relaxed text-neutral-400 text-pretty">{tr(depends.cancelled ? 'dependsCancelled' : 'dependsGeneric')}</p>;
  return <p className="relative z-10 flex gap-1 text-xs leading-relaxed text-neutral-400">
    <span className="shrink-0">{tr(depends.items.length > 1 ? 'dependsMany' : 'dependsOn')}:</span>{' '}
    <span className="flex min-w-0 flex-col items-start text-pretty">{depends.items.map(({ id: named, title }, index) => {
      const id = named ?? idByTitle.get(title);
      return <Fragment key={named ?? index}>{id
        ? <button type="button" onClick={() => onOpen(id)} className="text-left text-pretty text-violet-300 underline underline-offset-2 hover:text-violet-200 focus-visible:outline focus-visible:outline-2 focus-visible:outline-violet-300 [overflow-wrap:anywhere]">{title}</button>
        : <span className="[overflow-wrap:anywhere]">{title}</span>}</Fragment>;
    })}</span>
  </p>;
}
