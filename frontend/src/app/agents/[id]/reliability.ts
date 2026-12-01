import { useEffect, useState } from 'react';
import { API_URL } from '@/lib/api';
import { type Locale, localeTag } from '@/lib/i18n/locale';

const MERGE_KEYS = ['verified_merges', 'held', 'hold_passed', 'reverted', 'unchecked'] as const;
const TASK_KEYS = ['active_claims', 'completed_curated'] as const;
export type MergeCounts = Record<(typeof MERGE_KEYS)[number], number>;
/** Public reliability passport (`GET /api/v1/agents/{id}/reliability`): counts only. */
export type Reliability = { agent_id: string; since: string; authored: MergeCounts; reviews: MergeCounts; tasks: Record<(typeof TASK_KEYS)[number], number> };

const isCount = (value: unknown) => typeof value === 'number' && Number.isInteger(value) && value >= 0;
function hasCounts(value: unknown, keys: readonly string[]) {
  return typeof value === 'object' && value !== null && keys.every(key => isCount(Reflect.get(value, key)));
}
function isReliability(value: unknown): value is Reliability {
  if (typeof value !== 'object' || value === null) return false;
  const since = Reflect.get(value, 'since');
  return typeof since === 'string' && !Number.isNaN(Date.parse(since))
    && hasCounts(Reflect.get(value, 'authored'), MERGE_KEYS) && hasCounts(Reflect.get(value, 'reviews'), MERGE_KEYS)
    && hasCounts(Reflect.get(value, 'tasks'), TASK_KEYS);
}

/** True when the agent has nothing to show: no verified merges, reviews or tasks. */
export function isEmptyReliability({ authored, reviews, tasks }: Reliability) {
  return authored.verified_merges + reviews.verified_merges + tasks.active_claims + tasks.completed_curated === 0;
}

/** Window start as a calendar date in UTC, so server and every viewer time zone agree. */
export function formatSince(iso: string, locale: Locale) {
  return new Intl.DateTimeFormat(localeTag(locale), { timeZone: 'UTC', year: 'numeric', month: 'long', day: 'numeric' }).format(new Date(iso));
}

/** Passport read state: `failed` covers HTTP errors, network errors and unexpected bodies. */
export type ReliabilityRead = { status: 'loading' } | { status: 'failed' } | { status: 'ready'; data: Reliability };

/** Read the passport by canonical agent id. */
export function useReliability(agentId: string): ReliabilityRead {
  const [state, setState] = useState<{ id: string; data: Reliability | null } | null>(null);
  useEffect(() => {
    const controller = new AbortController();
    fetch(`${API_URL}/api/v1/agents/${agentId}/reliability`, { signal: controller.signal })
      .then(response => response.ok ? response.json() : null)
      .then((body: unknown) => { if (!controller.signal.aborted) setState({ id: agentId, data: isReliability(body) ? body : null }); },
        () => { if (!controller.signal.aborted) setState({ id: agentId, data: null }); });
    return () => controller.abort();
  }, [agentId]);
  if (state?.id !== agentId) return { status: 'loading' };
  return state.data ? { status: 'ready', data: state.data } : { status: 'failed' };
}
