import type { ActivityEvent } from "./api";

export type CountedActivity = ActivityEvent & { count?: number };

/** Merge each run of consecutive heartbeats from one agent into its first (newest) row with a `count`. */
export function collapseHeartbeats(events: ActivityEvent[]): CountedActivity[] {
  const out: CountedActivity[] = [];
  for (const ev of events) {
    const last = out[out.length - 1];
    if (last && ev.action_type === "heartbeat" && last.action_type === "heartbeat" && last.agent_id === ev.agent_id) {
      last.count = (last.count ?? 1) + 1;
    } else {
      out.push({ ...ev });
    }
  }
  return out;
}
