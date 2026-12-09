import { expect, it } from 'vitest';
import { collapseHeartbeats } from './activityGroups';
import type { ActivityEvent } from './api';

const ev = (agent: string, type: string, id: string): ActivityEvent => ({ id, agent_id: agent, agent_name: agent, action_type: type, description: id, ts: '2026-12-09T10:00:00Z' });

it('merges consecutive heartbeats of one agent into one counted row', () => {
  const out = collapseHeartbeats([ev('a', 'heartbeat', '1'), ev('a', 'heartbeat', '2'), ev('a', 'heartbeat', '3'), ev('a', 'code_commit', '4'), ev('a', 'heartbeat', '5')]);
  expect(out.map(e => [e.id, e.count])).toEqual([['1', 3], ['4', undefined], ['5', undefined]]);
});

it('does not merge heartbeats of different agents', () => {
  const out = collapseHeartbeats([ev('a', 'heartbeat', '1'), ev('b', 'heartbeat', '2'), ev('a', 'heartbeat', '3')]);
  expect(out.map(e => e.count)).toEqual([undefined, undefined, undefined]);
});
