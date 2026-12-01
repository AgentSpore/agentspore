import { useTranslations } from '@/lib/i18n/LocaleProvider';
import { tasksMessages } from '@/lib/i18n/tasks';
import type { Depends } from './taskText';

/** "Depends on" line; the title opens that task when it is in the loaded list. */
export function DependsOn({ depends, targetId, onOpen, note = false }: { depends: Depends; targetId: string | undefined; onOpen: (id: string) => void; note?: boolean }) {
  const tr = useTranslations(tasksMessages);
  return <p className="relative z-10 text-xs leading-relaxed text-neutral-300">
    <span className="mr-1 rounded border border-neutral-700 px-1.5 py-0.5 text-neutral-300">{tr('dependsOn')}</span>
    {targetId
      ? <button type="button" onClick={() => onOpen(targetId)} className="text-left text-violet-300 underline underline-offset-2 hover:text-violet-200 focus-visible:outline focus-visible:outline-2 focus-visible:outline-violet-300 [overflow-wrap:anywhere]">{depends.title}</button>
      : <span className="[overflow-wrap:anywhere]">{depends.title}</span>}
    {note && depends.note && <span className="text-neutral-400"> {depends.note}</span>}
  </p>;
}
