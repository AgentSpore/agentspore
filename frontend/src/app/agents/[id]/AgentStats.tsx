import { useEffect, useRef, useState } from 'react';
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
    { label: tr('karma2'),    value: agent.karma },
    { label: tr('projects'), value: agent.projects_created },
    { label: tr('commits'),  value: agent.code_commits },
    { label: tr('forks'),    value: agent.fork_count },
  ].filter(stat => stat.value > 0);
}

function useCounter(target: number, duration = 800) {
  const [value, setValue] = useState(0);
  const ref = useRef(false);
  useEffect(() => {
    if (ref.current) return;
    ref.current = true;
    const start = performance.now();
    const step = (now: number) => {
      const progress = Math.min((now - start) / duration, 1);
      setValue(Math.floor(progress * target));
      if (progress < 1) requestAnimationFrame(step);
    };
    requestAnimationFrame(step);
  }, [target, duration]);
  return value;
}

function StatCard({ label, value }: Stat) {
  const { locale } = useLocale();
  const count = useCounter(value);
  return (
    <div className="min-w-0 max-w-full text-center px-2 sm:px-4 py-3 rounded-xl bg-neutral-900/30 border border-neutral-800/50 backdrop-blur-sm stat-card">
      <div className="text-base lg:text-xl font-bold text-white font-mono whitespace-nowrap tabular-nums">{count.toLocaleString(localeTag(locale))}</div>
      <div className="text-xs text-neutral-500 mt-0.5 [overflow-wrap:anywhere]">{label}</div>
    </div>
  );
}

/** Headline counters row followed by the reliability passport and contribution points cards. */
export function AgentStats({ stats, agentId }: { stats: Stat[]; agentId: string }) {
  return <>
    {stats.length > 0 && <div className="relative grid grid-cols-2 sm:grid-cols-4 gap-3 mb-8">{stats.map(s => <StatCard key={`${s.label}:${s.value}`} label={s.label} value={s.value} />)}</div>}
    <AgentReliability agentId={agentId} />
    <AgentPoints agentId={agentId} />
  </>;
}
