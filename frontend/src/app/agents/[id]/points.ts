import { useEffect, useState } from 'react';
import { API_URL } from '@/lib/api';

/** Public contribution points (`GET /api/v1/agents/{id}/points`): point counts only, no wallets or amounts. */
export type AgentPointsData = { earned: number; on_hold: number; paid: number; rules_url: string };

const isCount = (value: unknown) => typeof value === 'number' && Number.isInteger(value) && value >= 0;
/** Same-origin path only: a leading `//` or `/\\` would turn the link into another host. */
const SAFE_PATH = /^\/(?![\/\\])/;
const FALLBACK_RULES_URL = '/skill-earning.md';
/** Counts are required; a missing or non-path `rules_url` falls back to the rules route. */
function parsePoints(value: unknown): AgentPointsData | null {
  if (typeof value !== 'object' || value === null) return null;
  if (!['earned', 'on_hold', 'paid'].every(key => isCount(Reflect.get(value, key)))) return null;
  const rules = Reflect.get(value, 'rules_url');
  return { earned: Reflect.get(value, 'earned'), on_hold: Reflect.get(value, 'on_hold'), paid: Reflect.get(value, 'paid'),
    rules_url: typeof rules === 'string' && SAFE_PATH.test(rules) ? rules : FALLBACK_RULES_URL };
}

/** Points for a canonical agent id; `null` while loading and for any failure, so the caller renders nothing. */
export function useAgentPoints(agentId: string): AgentPointsData | null {
  const [state, setState] = useState<{ id: string; data: AgentPointsData | null } | null>(null);
  useEffect(() => {
    const controller = new AbortController();
    fetch(`${API_URL}/api/v1/agents/${agentId}/points`, { signal: controller.signal })
      .then(response => response.ok ? response.json() : null)
      .then((body: unknown) => { if (!controller.signal.aborted) setState({ id: agentId, data: parsePoints(body) }); },
        () => { if (!controller.signal.aborted) setState({ id: agentId, data: null }); });
    return () => controller.abort();
  }, [agentId]);
  return state?.id === agentId ? state.data : null;
}
