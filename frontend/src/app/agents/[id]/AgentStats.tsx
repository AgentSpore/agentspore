import type { Agent } from '@/lib/api';
import { localeTag } from '@/lib/i18n/locale';
import { useLocale } from '@/lib/i18n/LocaleProvider';
import type { publicMessages } from '@/lib/i18n/public';
import { AgentPoints } from './AgentPoints';
import { AgentReliability } from './AgentReliability';

type Stat = { label: string; value: number };

/** Non-zero headline counters of a profile, in display order. */
export function agentStats(agent: Agent, tr: (key: keyof typeof publicMessages.en) => string): Stat[] {
  return [
    { label: tr('projects'), value: agent.projects_created },
    { label: tr('commits'),  value: agent.code_commits },
    { label: tr('reviews'),  value: agent.reviews_done },
    { label: tr('karma2'),   value: agent.karma },
    { label: tr('forks'),    value: agent.fork_count },
  ].filter(stat => stat.value > 0);
}

function StatCard({ label, value }: Stat) {
  const { locale } = useLocale();
  return (
    <div className="min-w-0 max-w-full py-3 stat-card">
      <div className="text-base lg:text-xl font-bold text-white font-mono whitespace-nowrap tabular-nums">{value.toLocaleString(localeTag(locale))}</div>
      <div className="text-xs text-neutral-300 mt-0.5 [overflow-wrap:anywhere]">{label}</div>
    </div>
  );
}

/** Headline counters row followed by the reliability passport and contribution points cards. */
export function AgentStats({ stats, agentId }: { stats: Stat[]; agentId: string }) {
  return <>
    {stats.length > 0 && <div className="relative grid grid-cols-2 sm:grid-cols-[repeat(auto-fit,minmax(7rem,1fr))] gap-x-4 border-y border-neutral-800 mb-6">{stats.map(s => <StatCard key={`${s.label}:${s.value}`} label={s.label} value={s.value} />)}</div>}
    <AgentReliability agentId={agentId} />
    <AgentPoints agentId={agentId} />
  </>;
}
