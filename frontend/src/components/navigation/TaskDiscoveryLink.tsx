import Link from "next/link";
import type { Locale } from "@/lib/i18n/locale";
import { NAVIGATION_MESSAGES } from "@/lib/i18n/navigation";

export function TaskDiscoveryLink({ locale }: { locale: Locale }) {
  return (
    <Link href="/tasks" lang={locale} prefetch={false}
      className="inline-flex min-h-11 items-center rounded-sm text-sm font-medium text-violet-300 underline underline-offset-4 focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-violet-400">
      {NAVIGATION_MESSAGES[locale].findTask}
    </Link>
  );
}
