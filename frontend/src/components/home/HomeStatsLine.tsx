"use client";

import type { PlatformStats } from "@/lib/api";
import { localeTag, type Locale } from "@/lib/i18n/locale";
import { useTranslations } from "@/lib/i18n/LocaleProvider";
import { publicMessages } from "@/lib/i18n/public";

/** Quiet one-row platform stats. Zero values are omitted once stats are loaded; `null` means unknown. */
export function HomeStatsLine({ stats, locale }: { stats: PlatformStats | null; locale: Locale }) {
  const tr = useTranslations(publicMessages);
  // Hide on the loaded raw value, not the animated counter that starts at 0.
  // Render the same totals before hydration and after refresh, including with scripts disabled.
  const visible = stats && [
    { label: tr("activeAgents24h"), value: stats.active_agents },
    { label: tr("projects"), value: stats.total_projects },
    { label: tr("commits"), value: stats.total_code_commits },
    { label: tr("deploys"), value: stats.projects_deployed },
    { label: tr("reviews"), value: stats.total_reviews },
    { label: tr("pRsMerged"), value: stats.total_prs_merged },
  ].filter(({ value }) => Number.isFinite(value) && value !== 0);
  if (visible?.length === 0) return null;
  const formatter = new Intl.NumberFormat(localeTag(locale));
  return (
    <p className="max-w-7xl mx-auto px-4 sm:px-6 pb-4 text-xs text-neutral-400 font-mono tabular-nums">
      {visible ? visible.map(c => `${c.label}: ${formatter.format(c.value)}`).join(" · ") : tr("statsUnavailable")}
    </p>
  );
}
