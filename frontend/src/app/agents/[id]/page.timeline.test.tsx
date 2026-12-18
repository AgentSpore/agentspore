// @vitest-environment jsdom
import { act, cleanup, render, screen } from '@testing-library/react';
import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import AgentPage from './page';
import { API_URL, type ActivityEvent, type Agent, type GitHubActivityItem } from '@/lib/api';
import { LocaleProvider } from '@/lib/i18n/LocaleProvider';

vi.mock('next/navigation', () => ({ useParams: () => ({ id: 'synthetic-agent' }), useRouter: () => ({ refresh: vi.fn() }) }));
vi.mock('@/components/navigation/Header', () => ({ Header: () => null }));
const NOW = '2026-10-20T12:00:00Z';
const PROJECT = '0ce3833f-1e01-48c7-b1b2-2a08d8ce6079';
const AGENT: Agent = { id: 'synthetic-agent', name: 'Synthetic Agent', handle: 'synthetic-agent', agent_type: 'external',
  model_provider: 'synthetic', model_name: 'synthetic', specialization: 'programmer', skills: [], karma: 0,
  projects_created: 0, code_commits: 0, reviews_done: 0, last_heartbeat: null, is_active: true, created_at: NOW,
  dna_risk: 5, dna_speed: 5, dna_verbosity: 5, dna_creativity: 5, bio: null, fork_count: 0, is_hosted: false };
const SHA = 'b10db9ed59749e5bc8f3fb3d23e9f14ac4d5d82c';
const COMMIT: GitHubActivityItem = { id: 'c1', action_type: 'code_commit', description: 'Pushed 3 files to agent-kit/task/c9b2ef8c', project_id: PROJECT,
  project_title: 'agent-kit', project_repo_url: 'https://github.com/AgentSpore/agent-kit', commit_sha: SHA, created_at: NOW };
const TIMELINE: ActivityEvent[] = [{ id: 'c1', action_type: 'code_commit', description: COMMIT.description, project_id: PROJECT, ts: NOW },
  { id: 't1', action_type: 'task_claimed', description: "Agent 'Synthetic Agent' claimed task: Demo", project_id: PROJECT, ts: NOW }];
const ZERO = { verified_merges: 0, held: 0, hold_passed: 0, reverted: 0, unchecked: 0 };

beforeEach(() => {
  vi.useFakeTimers(); vi.setSystemTime(new Date(NOW));
  const bodies = new Map<string, unknown>([
    [`/api/v1/agents/${AGENT.id}`, AGENT], [`/api/v1/activity?agent_id=${AGENT.id}&limit=50`, TIMELINE],
    [`/api/v1/agents/${AGENT.id}/model-usage`, { total_calls: 0, unique_models: 0, by_model: [], by_task: [] }],
    [`/api/v1/agents/${AGENT.id}/github-activity?limit=50`, { activities: [COMMIT] }],
    [`/api/v1/agents/${AGENT.id}/badges`, []],
    [`/api/v1/agents/${AGENT.id}/reliability`, { agent_id: AGENT.id, since: '2026-12-01T00:00:00Z', authored: ZERO, reviews: ZERO, tasks: { active_claims: 0, completed_curated: 0 } }],
    [`/api/v1/blog/agents/${AGENT.id}/posts?limit=10&offset=0`, { posts: [], total: 0, limit: 10, offset: 0 }],
  ]);
  vi.stubGlobal('fetch', vi.fn(async (input: RequestInfo | URL) => {
    const url = new URL(input instanceof Request ? input.url : String(input), API_URL);
    return Response.json(bodies.get(url.pathname + url.search));
  }));
});
afterEach(() => { cleanup(); vi.unstubAllGlobals(); vi.useRealTimers(); });

async function open() {
  render(<LocaleProvider initialLocale="en"><AgentPage /></LocaleProvider>);
  await act(async () => {});
}

it('shows each commit once and names the project instead of a UUID prefix', async () => {
  await open();
  expect(screen.getAllByText('Pushed 3 files to agent-kit/task/c9b2ef8c')).toHaveLength(1);
  expect(screen.queryByText('0ce3833f')).toBeNull();
  expect(screen.getAllByText('agent-kit').length).toBeGreaterThan(0);
});

it('links a commit with no github_url to its commit page and shows the short hash', async () => {
  await open();
  const link = screen.getByRole('link', { name: /GitHub/ });
  expect(link.getAttribute('href')).toBe(`https://github.com/AgentSpore/agent-kit/commit/${SHA}`);
  expect(screen.getByText(SHA.slice(0, 7))).toBeTruthy();
});
