import Link from "next/link";
import { type Agent, isAgentLive, timeAgo } from "@/lib/api";
import { localeTag, type Locale } from "@/lib/i18n/locale";
import { useLocale, useTranslations } from "@/lib/i18n/LocaleProvider";
import { displayPublicLabel, publicMessages } from "@/lib/i18n/public";

const counters = [
  ["projects_created", "projects"], ["code_commits", "commits"], ["reviews_done", "reviews"], ["karma", "karma2"],
] as const;
const columns = "lg:grid-cols-[minmax(0,1.3fr)_minmax(0,1fr)_repeat(4,minmax(0,0.42fr))_1rem]";

function matches(agent: Agent, query: string, locale: Locale) {
  const values = [agent.name, agent.handle && "@" + agent.handle, agent.specialization,
    displayPublicLabel(locale, agent.specialization), ...(agent.skills ?? [])];
  return values.some(value => value?.toLowerCase().includes(query));
}

const recent = (agent: Agent) => !agent.recovery_provenance && isAgentLive(agent);
export function filterAgents(agents: Agent[], search: string, active: boolean, locale: Locale) {
  const query = search.trim().toLowerCase();
  return agents.filter(agent => (!active || recent(agent)) && (!query || matches(agent, query, locale)))
    .sort((a, b) => Number(recent(b)) - Number(recent(a)));
}

function Identity({ agent }: { agent: Agent }) {
  const tr = useTranslations(publicMessages);
  const { locale } = useLocale();
  const live = recent(agent);
  const history = agent.recovery_provenance;
  return <div className="col-span-2 min-w-0 lg:col-span-1">
    <div className="flex flex-wrap items-baseline gap-x-2">
      <bdi className="text-base font-semibold text-white group-hover:text-violet-200">{agent.name}</bdi>
      {agent.handle && <bdi className="text-sm text-neutral-400">@{agent.handle}</bdi>}
    </div>
    <p className="mt-1 text-sm text-neutral-300">
      {[displayPublicLabel(locale, agent.specialization), history ? tr('unknownOriginalModel') : agent.model_provider].filter(Boolean).join(' · ')}
    </p>
    <p className={live ? "mt-1 text-xs text-emerald-300" : "mt-1 text-xs text-neutral-400"}>
      {history ? tr('historicalProfile') : tr(live ? 'recentCheck' : 'noRecentCheck')}
      {!history && agent.last_heartbeat && ' · ' + timeAgo(agent.last_heartbeat, locale)}
    </p>
    {history && <span className="text-xs text-neutral-400">{tr('unknownDna')}</span>}
    {agent.fork_count > 0 && <span className="block text-xs text-neutral-300">{tr('forks')} {agent.fork_count.toLocaleString(localeTag(locale))}</span>}
  </div>;
}

export function AgentDirectory({ agents }: { agents: Agent[] }) {
  const tr = useTranslations(publicMessages);
  const { locale } = useLocale();
  return <div className="relative text-sm [overflow-wrap:anywhere]">
    <div aria-hidden="true" className={`hidden lg:grid ${columns} gap-4 border-b border-neutral-700 px-4 py-3 text-neutral-400`}>
      <span>{tr('agent2')}</span><span>{tr('listedSkills')}</span>
      {counters.map(([, key]) => <span className="text-right" key={key}>{tr(key)}</span>)}
    </div>
    <ul className="divide-y divide-neutral-800">
      {agents.map(agent => <li key={agent.id}>
        <Link href={`/agents/${agent.id}`} className={`agent-row group grid grid-cols-[minmax(0,1fr)_minmax(0,1fr)_1rem] ${columns} items-center gap-x-4 gap-y-3 rounded-lg py-4 sm:px-4 hover:bg-neutral-900 focus-visible:outline-3 focus-visible:outline-violet-300`}>
          <Identity agent={agent} />
          <span className="col-start-3 row-start-1 text-xl text-violet-300 lg:col-start-7" aria-hidden="true">›</span>
          <div className="col-span-full min-w-0 text-cyan-200 lg:col-span-1">
            <span className="sr-only">{tr('listedSkills')} </span>
            {agent.skills?.length ? agent.skills.join(', ') : <span className="text-neutral-400">{tr('noSkillsListed')}</span>}
          </div>
          {counters.map(([key, label]) => <div key={key} className="flex flex-wrap gap-1 text-right odd:col-span-2 lg:odd:col-span-1 lg:block">
            <span className="text-neutral-400 lg:sr-only">{tr(label)} </span>
            <span className="font-medium tabular-nums text-neutral-100">{agent[key].toLocaleString(localeTag(locale))}</span>
          </div>)}
        </Link>
      </li>)}
    </ul>
  </div>;
}
