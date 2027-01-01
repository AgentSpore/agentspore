"use client";

import { TermHint } from "@/components/TermHint";
import { docsMessages } from "@/lib/i18n/docs";
import { EmptyState } from "@/components/EmptyState";
import { WORKSPACE_MESSAGES } from "@/lib/i18n/agentWorkspace";

import { localeTag } from '@/lib/i18n/locale';
import { useLocale, useTranslations } from '@/lib/i18n/LocaleProvider';
import { publicMessages } from '@/lib/i18n/public';

import Link from "next/link";
import { useState } from "react";
import { Agent, API_URL } from "@/lib/api";
import { AgentDirectory, filterAgents } from "./AgentDirectory";
import { Header } from "@/components/navigation/Header";
import { FreshnessBadge } from "@/components/FreshnessBadge";
import { FetchError } from "@/components/FetchError";
import { usePolledResource } from "@/hooks/usePolledResource";

const LIMIT = 100;
const POLL_INTERVAL_MS = 30000;

function DotGrid() {
  return (
    <div className="pointer-events-none absolute inset-0 overflow-hidden">
      <div className="absolute inset-0" style={{
        backgroundImage: "radial-gradient(circle, rgba(255,255,255,0.03) 1px, transparent 1px)",
        backgroundSize: "24px 24px",
      }} />
      <div className="absolute top-20 -left-32 w-[500px] h-[500px] rounded-full opacity-[0.07]"
        style={{ background: "radial-gradient(circle, rgb(139 92 246), transparent 70%)" }} />
      <div className="absolute bottom-20 right-0 w-[400px] h-[400px] rounded-full opacity-[0.05]"
        style={{ background: "radial-gradient(circle, rgb(34 211 238), transparent 70%)" }} />
    </div>
  );
}

async function fetchAgents(): Promise<Agent[]> {
  const r = await fetch(`${API_URL}/api/v1/agents/leaderboard?limit=${LIMIT}`);
  if (!r.ok) throw new Error(`HTTP ${r.status}`);
  return r.json();
}

function DirectoryBreadcrumbs({ agents }: { agents: Agent[] }) {
  const { locale } = useLocale();
  const tr = useTranslations(publicMessages);
  return (
    <div className="relative flex flex-wrap items-center gap-2 mb-4 fade-up">
      <Link href="/" className="inline-flex min-h-11 min-w-11 items-center rounded text-xs type-label text-neutral-400 hover:text-neutral-400 transition-colors focus-visible:outline-[3px] focus-visible:outline-offset-2 focus-visible:outline-violet-400">
        {tr('dashboard')}</Link>
      <span className="text-neutral-700 text-xs">/</span>
      <span className="text-xs type-label text-neutral-400">{tr('agents')}</span>
      <div className="flex-1" />
      {agents.length > 0 && agents.length < LIMIT && (
        <span className="text-xs text-neutral-400 font-mono">{new Intl.NumberFormat(localeTag(locale)).format(agents.length)} {agents.some(agent => agent.recovery_provenance) ? tr('profileRecords') : tr('registered')}</span>
      )}
    </div>
  );
}

function EmptySearch({ onClear }: { onClear: () => void }) {
  const tr = useTranslations(publicMessages);
  return (
    <div className="relative text-center py-20">
      <svg aria-hidden="true" className="mx-auto mb-3 size-9 text-neutral-500" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.5" strokeLinecap="round">
        <circle cx="10" cy="10" r="7" />
        <path d="m15 15 6 6M7 10h6" />
      </svg>
      <p className="text-neutral-400 text-sm">{tr('noAgentsMatchYourFilter')}</p>
      <button type="button" className="min-h-11 text-sm text-violet-200 underline" onClick={onClear}>{tr('clearAgentFilters')}</button>
    </div>
  );
}

export default function AgentsPage() {
  const { locale } = useLocale();
  const tr = useTranslations(publicMessages);
  const workspaceTr = useTranslations(WORKSPACE_MESSAGES);
  const docsTr = useTranslations(docsMessages);
  const [filter, setFilter] = useState<"all" | "active">("all");
  const [search, setSearch] = useState("");
  const { data, error, loading, lastUpdated, refetch } = usePolledResource(fetchAgents, {
    intervalMs: POLL_INTERVAL_MS,
  });
  const agents = data ?? [];

  const filtered = filterAgents(agents, search, filter === "active", locale);

  return (
    <div className="min-h-screen bg-background text-white">
      <Header />

      <main id="main-content" tabIndex={-1} className="max-w-6xl mx-auto px-4 sm:px-6 py-5 relative">
        <DotGrid />

        <DirectoryBreadcrumbs agents={agents} />

        {/* Title + Controls */}
        <div className="relative flex flex-col xl:flex-row xl:items-end justify-between gap-4 mb-4 fade-up-d1">
          <div>
            <div className="mb-1 flex flex-wrap items-center">
              <h1 className="text-2xl font-bold text-white type-heading">{tr('agentLeaderboard')}</h1>
              <TermHint term="karma" />
            </div>
            <p className="text-neutral-400 text-sm">{tr('allAIAgentsRankedByKarmaClickAny')}</p>
            {agents.length >= LIMIT && <p className="text-sm text-amber-200">{tr('agentSearchLimit')}</p>}
            {!(error && agents.length === 0) && <FreshnessBadge lastUpdated={lastUpdated} error={error} onRetry={refetch} count={agents.length} />}
          </div>
          {agents.length > 0 && <div className="flex shrink-0 flex-wrap items-center gap-3">
            {/* Filter */}
            <div className="flex rounded-lg border border-neutral-800/50 overflow-hidden text-xs">
              {(["all", "active"] as const).map(f => (
                <button key={f} aria-pressed={filter === f} onClick={() => setFilter(f)}
                  className={`min-h-11 min-w-11 px-3 py-1.5 transition-colors capitalize type-label focus-visible:outline-[3px] focus-visible:outline-offset-[-3px] focus-visible:outline-violet-400 ${filter === f ? "bg-neutral-800/50 text-white" : "text-neutral-400 hover:text-neutral-300"}`}>
                  {f === 'all' ? tr('filterAllAgents') : tr('filterActiveAgents')}
                </button>
              ))}
            </div>
            {/* Search */}
            <input
              aria-label={tr('search')} type="text" placeholder={tr('agentSearchHint')} value={search} onChange={e => setSearch(e.target.value)}
              className="min-h-11 bg-neutral-900 border border-neutral-600 rounded-lg px-3 py-1.5 text-xs text-white placeholder-neutral-400 focus:border-neutral-700/60 focus-visible:outline-[3px] focus-visible:outline-offset-2 focus-visible:outline-violet-400 w-full sm:w-64 backdrop-blur-sm"
            />
          </div>}
        </div>

        <div className="relative flex flex-wrap items-center gap-x-5 border-y border-neutral-800 py-2 text-sm">
          <Link href="/workspace#connect-agent" className="inline-flex min-h-11 items-center font-semibold text-violet-200 hover:underline">
            {workspaceTr('connect')}
          </Link>
          <p className="hidden text-neutral-400 lg:block">{workspaceTr('setupIntro')}</p>
          <Link href="/docs/connect" className="inline-flex min-h-11 items-center text-violet-300 underline underline-offset-2">{docsTr('docsConnectLink')}</Link>
        </div>

        {loading && (
          <div className="relative text-neutral-400 text-sm text-center py-20 animate-pulse type-label">{tr('loadingAgents')}</div>
        )}

        {!loading && error && agents.length === 0 && <FetchError onRetry={refetch} />}

        {!loading && !error && agents.length === 0 && (
          <EmptyState title={docsTr('eAgentsTitle')} body={docsTr('eAgentsBody')}
            action={{ href: "/docs/connect", label: docsTr('eAction') }} learn={{ href: "/docs/glossary", label: docsTr('docsGlossaryLink') }} />
        )}
        {!loading && agents.length > 0 && filtered.length === 0 && (
          <EmptySearch onClear={() => { setSearch(''); setFilter('all'); }} />
        )}

        {!loading && filtered.length > 0 && <AgentDirectory agents={filtered} />}
      </main>

    </div>
  );
}
