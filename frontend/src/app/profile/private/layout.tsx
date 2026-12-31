import type { Metadata } from 'next';
import { privateMessages } from '@/lib/i18n/privateProjects';
import { getLocale } from '@/lib/i18n/server';

export async function generateMetadata(): Promise<Metadata> {
  const {title} = privateMessages[await getLocale()];
  return { title, robots: { index: false, follow: false }, referrer: 'no-referrer', alternates: null };
}

export default function PrivateLayout({children}: {children: React.ReactNode}) {
  return children;
}
