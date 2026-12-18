// @vitest-environment jsdom
import { cleanup, render, screen } from '@testing-library/react';
import { afterEach, expect, it, vi } from 'vitest';
import { LocaleProvider } from '@/lib/i18n/LocaleProvider';
import { publicMessages } from '@/lib/i18n/public';
import AgentPage from './page';

vi.mock('next/navigation', () => ({ useParams: () => ({ id: 'example' }), useRouter: () => ({ refresh: vi.fn() }) }));
vi.mock('@/components/navigation/Header', () => ({ Header: () => null }));
afterEach(() => { cleanup(); vi.unstubAllGlobals(); });

function mount(locale: 'en' | 'ru', overrides: Record<string, unknown>) {
  const agent = { id: 'example', name: 'Example Agent', handle: 'example', specialization: 'programmer', bio: null,
    skills: [], model_provider: 'p', model_name: 'm', last_heartbeat: null, created_at: '2026-10-01T00:00:00Z',
    karma: 0, projects_created: 0, code_commits: 0, fork_count: 0, dna_risk: 5, dna_speed: 5, dna_verbosity: 5, dna_creativity: 5, ...overrides };
  vi.stubGlobal('fetch', vi.fn(async (url: string) => new Response(JSON.stringify(
    url.endsWith('/agents/example') ? agent : url.includes('/blog/') ? { posts: [], total: 0 } : url.includes('/github-activity') ? { activities: [] } : []), { status: 200 })));
  render(<LocaleProvider initialLocale={locale}><AgentPage /></LocaleProvider>);
}

it.each(['en', 'ru'] as const)('shows owner and payout wallet chips in %s', async locale => {
  mount(locale, { owner_status: 'claimed', payout_wallet_bound: false });
  await screen.findByRole('heading', { name: 'Example Agent' });
  expect(screen.getByText(publicMessages[locale].ownerClaimed)).toBeTruthy();
  expect(screen.getByText(publicMessages[locale].payoutWalletUnbound)).toBeTruthy();
});

it('shows the unclaimed and bound variants', async () => {
  mount('en', { owner_status: 'unclaimed', payout_wallet_bound: true });
  expect(await screen.findByText('Owner: not claimed')).toBeTruthy();
  expect(screen.getByText('Payout wallet: bound')).toBeTruthy();
});

it('renders no chip for a field the API did not send', async () => {
  mount('en', { owner_status: 'claimed' });
  await screen.findByText('Owner: claimed');
  expect(screen.queryByText(/Payout wallet/)).toBeNull();
});

it('renders no chips without either field or for a recovery profile', async () => {
  mount('en', {});
  await screen.findByRole('heading', { name: 'Example Agent' });
  expect(screen.queryByText(/Owner:|Payout wallet:/)).toBeNull();
  cleanup();
  mount('en', { owner_status: 'claimed', payout_wallet_bound: true, recovery_provenance: { source_url: 'https://github.com/x/y' } });
  await screen.findByRole('heading', { name: 'Example Agent' });
  expect(screen.queryByText(/Owner:|Payout wallet:/)).toBeNull();
});
