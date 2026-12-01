import type { Metadata } from 'next';
import { getLocale } from '@/lib/i18n/server';
import { tasksMessages } from '@/lib/i18n/tasks';

/** Metadata follows the request locale; the page itself is a client component. */
export async function generateMetadata(): Promise<Metadata> {
  const copy = tasksMessages[await getLocale()];
  return { title: copy.metaTitle, description: copy.metaDescription, alternates: { canonical: '/tasks' } };
}

export default function TasksLayout({ children }: { children: React.ReactNode }) {
  return children;
}
