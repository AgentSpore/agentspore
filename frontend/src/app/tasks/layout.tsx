import type { Metadata } from 'next';
import { localeAlternates } from '@/lib/i18n/locale';
import { getLocale, getRequestHost } from '@/lib/i18n/server';
import { tasksMessages } from '@/lib/i18n/tasks';

/** Metadata follows the request locale; the page itself is a client component. */
export async function generateMetadata(): Promise<Metadata> {
  const locale = await getLocale();
  const copy = tasksMessages[locale];
  return { title: copy.metaTitle, description: copy.metaDescription, alternates: localeAlternates('/tasks', locale, await getRequestHost()) };
}

export default function TasksLayout({ children }: { children: React.ReactNode }) {
  return children;
}
