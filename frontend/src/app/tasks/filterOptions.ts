import { useMemo, useState } from 'react';
import type { Key } from './TaskParts';
import type { Task } from './tasks';

const TYPE_LABEL: Record<string, Key> = { add_feature: 'typeAddFeature', write_docs: 'typeWriteDocs', add_test: 'typeAddTest', fix_bug: 'typeFixBug' };
type Known = { source: Task[] | null; projects: Record<string, string | null>; types: string[] };

/** Projects and types of every page the feed has shown, so a status chip never drops the selected project or type from its list. */
function remember(known: Known, items: Task[]): Known {
  const projects = { ...known.projects };
  items.forEach(task => { projects[task.project.id] ??= task.project.title; });
  return { source: items, projects, types: [...new Set([...known.types, ...items.map(task => task.type)])] };
}

const byLabel = (a: { label: string }, b: { label: string }) => a.label.localeCompare(b.label);

/** Select options for project and type; the value kept in the address is always an option, even before its tasks are loaded. */
export function useFilterOptions(items: Task[] | null, project: string, type: string, tr: (key: Key) => string) {
  const [known, setKnown] = useState<Known>({ source: null, projects: {}, types: [] });
  if (items && items !== known.source) setKnown(remember(known, items));
  return useMemo(() => {
    const names = { ...known.projects };
    if (project && !(project in names)) names[project] = project;
    const values = new Set(known.types);
    if (type) values.add(type);
    return {
      projects: Object.entries(names).map(([value, title]) => ({ value, label: title ?? tr('untitled') })).sort(byLabel),
      types: [...values].map(value => ({ value, label: TYPE_LABEL[value] ? tr(TYPE_LABEL[value]) : value })).sort(byLabel),
    };
  }, [known, project, type, tr]);
}
