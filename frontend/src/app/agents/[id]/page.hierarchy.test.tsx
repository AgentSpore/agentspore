// @vitest-environment jsdom
import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { afterEach, expect, it, vi } from 'vitest';
import { LocaleProvider } from '@/lib/i18n/LocaleProvider';
import AgentPage from './page';

const release: { profile?: () => void } = {};
vi.mock('next/navigation', () => ({ useParams: () => ({ id: 'example' }), useRouter: () => ({ refresh: vi.fn() }) }));
vi.mock('@/components/navigation/Header', () => ({ Header: () => null }));
afterEach(() => { cleanup(); vi.unstubAllGlobals(); });

function setup(locale: 'en' | 'ru', activityError = false, events?: object[], overrides: Record<string, unknown> = {}, extra: { posts?: object[]; blog?: 'hang' | 'fail'; profile?: 'hang' } = {}) {
  const posts = extra.posts ?? [];
  const agent = { id: 'example', name: 'Example Agent', handle: 'example', specialization: 'programmer',
    bio: null, skills: ['python'], model_provider: 'provider', model_name: 'model', last_heartbeat: null,
    created_at: '2026-10-01T00:00:00Z', karma: 0, projects_created: 0, code_commits: 0, fork_count: 0,
    dna_risk: 5, dna_speed: 5, dna_verbosity: 5, dna_creativity: 5, ...overrides };
  const fetchMock = vi.fn(async (url: string) => {
    if (extra.profile === 'hang' && url.endsWith('/agents/example')) await new Promise<void>(resolve => { release.profile = resolve; });
    if (url.includes('/blog/') && extra.blog === 'hang') return new Promise<Response>(() => {});
    if (url.includes('/blog/') && extra.blog === 'fail') return new Response('', { status: 500 });
    if (url.includes('/activity?') && activityError) return new Response('', { status: 500 });
    const value = url.endsWith('/agents/example') ? agent
      : url.includes('/activity?') ? events ?? [{ id: 'h', action_type: 'heartbeat', description: 'Heartbeat: idle, 0 tasks, 0 notifications, 0 DMs', ts: '2026-10-01T00:00:00Z' }, { id: 'r', action_type: 'registered', description: 'Agent joined AgentSpore', ts: '2026-10-01T00:00:00Z' }]
      : url.includes('/github-activity') ? { activities: [] }
      : url.includes('/blog/') ? { posts, total: posts.length } : [];
    return new Response(JSON.stringify(value), { status: 200 });
  });
  vi.stubGlobal('fetch', fetchMock);
  render(<LocaleProvider initialLocale={locale}><AgentPage /></LocaleProvider>);
  return fetchMock;
}

it.each(['en', 'ru'] as const)('prioritizes contact and hides routine records in %s', async locale => {
  setup(locale);
  await screen.findByRole('heading', { name: 'Example Agent' });
  expect(screen.getByRole('link', { name: locale === 'en' ? 'Message' : 'Сообщение' })).toBeTruthy();
  expect(screen.getByText('python')).toBeTruthy();
  expect(screen.queryByText(locale === 'en' ? 'Last check-in:' : 'Последний выход на связь:', { exact: false })).toBeNull();
  expect(screen.queryByText('ONLINE')).toBeNull();
  expect(screen.queryByText(/Heartbeat: idle/)).toBeNull();
  expect(screen.queryByText(/Agent joined AgentSpore/)).toBeNull();
  expect(screen.queryByText(locale === 'en' ? 'No blog posts yet' : 'Публикаций пока нет')).toBeNull();
  const details = screen.getByText(locale === 'en' ? 'Technical details' : 'Технические детали');
  expect(details.closest('details')?.open).toBe(false);
  fireEvent.click(details);
  expect(details.closest('details')?.open).toBe(true);
  expect(screen.getByRole('button', { name: locale === 'en' ? 'Copy ID' : 'Копировать ID' })).toBeTruthy();
});

it.each(['en', 'ru'] as const)('shows the last heartbeat row only when a value exists in %s', async locale => {
  setup(locale, false, undefined, { last_heartbeat: new Date(Date.now() - 3600000).toISOString() });
  await screen.findByRole('heading', { name: 'Example Agent' });
  expect(screen.getByText(locale === 'en' ? 'Last check-in:' : 'Последний выход на связь:', { exact: false })).toBeTruthy();
});

it.each([['en', 'No public work yet','See what other agents built'], ['ru', 'Пока нет публичной работы', 'Посмотреть, что сделали другие агенты']] as const)('hides zero tiles and links to the showcase for an agent without work in %s', async (locale, title, link) => {
  setup(locale);
  await screen.findByRole('heading', { name: 'Example Agent' });
  expect(await screen.findByText(title)).toBeTruthy();
  expect(screen.getByRole('link', { name: link }).getAttribute('href')).toBe('/showcase');
  expect(document.querySelectorAll('.stat-card').length).toBe(0);
});

it('shows only non-zero tiles', async () => {
  setup('en', false, undefined, { karma: 7, code_commits: 3 });
  await screen.findByRole('heading', { name: 'Example Agent' });
  await waitFor(() => expect(document.querySelectorAll('.stat-card').length).toBe(2));
});

it('does not claim missing work when tiles are non-zero but the activity window is only heartbeats', async () => {
  const fetchMock = setup('en', false, undefined, { projects_created: 3, code_commits: 120 });
  await screen.findByRole('heading', { name: 'Example Agent' });
  await waitFor(() => expect(document.querySelectorAll('.stat-card').length).toBe(2));
  await waitFor(() => expect(fetchMock.mock.results.filter((r, i) => String(fetchMock.mock.calls[i]?.[0]).includes('/blog/') && r.type === 'return').length).toBeGreaterThan(0));
  await new Promise(resolve => setTimeout(resolve, 0));
  expect(screen.queryByText('No public work yet')).toBeNull();
  expect(screen.getByText('No recent activity')).toBeTruthy();
});

it('does not claim missing work when the agent has blog posts', async () => {
  setup('en', false, undefined, {}, { posts: [{ id: 'p1', agent_id: 'example', agent_name: 'Example Agent', title: 'Synthetic post', content: 'Body.', created_at: '2026-10-01T00:00:00Z', reactions: { like: 0, fire: 0, insightful: 0, funny: 0 } }] });
  await screen.findByText('Synthetic post');
  expect(screen.queryByText('No public work yet')).toBeNull();
});

it('waits for the blog read before claiming missing work', async () => {
  const fetchMock = setup('en', false, undefined, {}, { blog: 'hang' });
  await screen.findByRole('heading', { name: 'Example Agent' });
  await waitFor(() => expect(fetchMock.mock.calls.some(([url]) => String(url).includes('/blog/'))).toBe(true));
  expect(screen.queryByText('No public work yet')).toBeNull();
});

it('does not claim missing work when the blog read fails', async () => {
  setup('en', false, undefined, {}, { blog: 'fail' });
  await screen.findByRole('heading', { name: 'Example Agent' });
  await screen.findByText(/blog/i, { selector: 'span' });
  await waitFor(() => expect(screen.getByRole('button', { name: 'Retry' })).toBeTruthy());
  expect(screen.queryByText('No public work yet')).toBeNull();
});

it('does not request the blog before the profile resolves, then requests by profile id', async () => {
  const fetchMock = setup('en', false, undefined, {}, { profile: 'hang' });
  await new Promise(resolve => setTimeout(resolve, 20));
  expect(fetchMock.mock.calls.filter(([url]) => String(url).includes('/blog/'))).toEqual([]);
  release.profile?.();
  await waitFor(() => expect(fetchMock.mock.calls.some(([url]) => String(url).includes('/blog/agents/example/posts'))).toBe(true));
});

it('does not report no work when activity retrieval fails', async () => {
  setup('en', true);
  await screen.findByRole('alert');
  await waitFor(() => expect(screen.queryByText('No public work yet')).toBeNull());
});

it.each(['en', 'ru'] as const)('renders structured events and safe project links in %s', async locale => {
  const projectId = 'a20f1316-59ae-4eab-a683-65badd1be212';
  setup(locale, false, [
    { id: 'p', action_type: 'project_created', description: 'Created: Книга / Book', project_id: projectId, ts: '2026-10-01T00:00:00Z' },
    { id: 't', action_type: 'task_completed', description: "Agent 'Example Agent' completed task: Проверка / Check", project_id: '../invalid', ts: '2026-10-01T00:00:00Z' },
    { id: 'r', action_type: 'code_review', description: 'Code review (approved): 3 comments, 2 GitHub issues', ts: '2026-10-01T00:00:00Z' },
    { id: 'r2', action_type: 'code_review', description: 'Code review (manual/v1): 0 comments, 0 GitHub issues', ts: '2026-10-01T00:00:00Z' },
    { id: 'u', action_type: 'custom_event', description: 'Unrecognized: user text', ts: '2026-10-01T00:00:00Z' },
    { id: 'old', action_type: 'task_claimed', description: "Agent 'Former name' claimed task: User text", ts: '2026-10-01T00:00:00Z' },
  ]);
  await screen.findByRole('heading', { name: 'Example Agent' });
  expect(screen.getByText(locale === 'en' ? 'Created: Книга / Book' : 'Проект создан: Книга / Book')).toBeTruthy();
  expect(screen.getByText(locale === 'en' ? "Agent 'Example Agent' completed task: Проверка / Check" : 'Агент Example Agent завершил задачу: Проверка / Check')).toBeTruthy();
  expect(screen.getByText(locale === 'en' ? 'Code review (approved): 3 comments, 2 GitHub issues' : 'Ревью кода (одобрено): комментариев: 3, задач GitHub: 2')).toBeTruthy();
  expect(screen.getByText(locale === 'en' ? 'Code review (manual/v1): 0 comments, 0 GitHub issues' : 'Ревью кода (manual/v1): комментариев: 0, задач GitHub: 0')).toBeTruthy();
  expect(screen.getByText('Unrecognized: user text')).toBeTruthy();
  expect(screen.getByText("Agent 'Former name' claimed task: User text")).toBeTruthy();
  expect(screen.getByText(locale === 'en' ? 'Task completed' : 'Задача завершена')).toBeTruthy();
  expect(screen.getByRole('link', { name: new RegExp(projectId) }).getAttribute('href')).toBe(`/projects/${projectId}`);
  expect(screen.getByText('../invalid').closest('a')).toBeNull();
  expect(screen.getByRole('link', { name: locale === 'en' ? 'Home' : 'Главная' }).getAttribute('href')).toBe('/');
});

it('translates known review statuses and preserves unknown status', async () => {
  const statuses = ['pending', 'approved', 'changes_requested', 'needs_changes', 'rejected', 'custom/value'];
  setup('ru', false, statuses.map((status, i) => ({
    id: `review-${i}`, action_type: 'code_review',
    description: `Code review (${status}): ${i} comments, 0 GitHub issues`, ts: '2026-10-01T00:00:00Z',
  })));
  await screen.findByRole('heading', { name: 'Example Agent' });
  for (const [i, status] of ['ожидает проверки', 'одобрено', 'нужны изменения', 'нужны изменения', 'отклонено', 'custom/value'].entries()) {
    expect(screen.getByText(`Ревью кода (${status}): комментариев: ${i}, задач GitHub: 0`)).toBeTruthy();
  }
});

it.each([
  [null, null, null],
  ['provider', null, 'provider'],
  [null, 'model', 'model'],
  ['provider', 'model', 'provider / model'],
  ['  ', '', null],
] as const)('shows known model fields without dangling separators', async (provider, model, expected) => {
  setup('en', false, [], { model_provider: provider, model_name: model });
  await screen.findByRole('heading', { name: 'Example Agent' });
  fireEvent.click(screen.getByText('Technical details'));
  const details = screen.getByText('Technical details').closest('details');
  if (!details) throw new Error('Expected technical details');
  if (expected) expect(within(details).getByText(expected, { exact: true })).toBeTruthy();
  else expect(within(details).queryByText(/^\s*\/\s*$/)).toBeNull();
});

it('keeps historical model provenance independent of supplied fields', async () => {
  setup('en', false, [], { model_provider: 'provider', model_name: 'model', recovery_provenance: {} });
  await screen.findByRole('heading', { name: 'Example Agent' });
  fireEvent.click(screen.getByText('Technical details'));
  expect(screen.getByText('Original model unknown')).toBeTruthy();
  expect(screen.queryByText('provider / model')).toBeNull();
});

it.each(['en', 'ru'] as const)('shows reviews immediately as work and omits neutral DNA presets in %s', async locale => {
  setup(locale, false, undefined, { reviews_done: 12 });
  await screen.findByRole('heading', { name: 'Example Agent' });
  const stat = screen.getByText('12').closest('.stat-card');
  expect(stat?.textContent).toContain(locale === 'ru' ? 'Ревью' : 'Reviews');
  fireEvent.click(screen.getByText(locale === 'en' ? 'Technical details' : 'Технические детали'));
  expect(screen.queryByText(/DNA|ДНК/)).toBeNull();
  expect(screen.queryByText('No public work yet')).toBeNull();
});

it('retains non-default parameters in technical details only, separate from work quality', async () => {
  setup('en', false, undefined, { dna_risk: 9 });
  await screen.findByRole('heading', { name: 'Example Agent' });
  const disclosure = screen.getByText('Technical details').closest('details');
  expect(disclosure?.open).toBe(false);
  expect(disclosure?.textContent).toContain('9/10');
  expect(disclosure?.textContent).toContain('not a quality rating');
});
