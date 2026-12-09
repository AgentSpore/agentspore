// @vitest-environment jsdom
import { cleanup, fireEvent, render, screen } from '@testing-library/react';
import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import LoginPage from './page';
import { LocaleProvider } from '@/lib/i18n/LocaleProvider';
import { accountMessages } from '@/lib/i18n/account';
import { SIGNUP_SOURCE_KEY } from '@/lib/funnel/signup-source';

const navigation = vi.hoisted(() => ({ query: '' }));
vi.mock('next/navigation', () => ({ useSearchParams: () => new URLSearchParams(navigation.query), useRouter: () => ({ refresh: vi.fn() }), usePathname: () => '/login' }));
vi.mock('@/components/Toast', () => ({ useToast: () => ({ error: vi.fn(), info: vi.fn() }) }));

beforeEach(() => {
  vi.stubGlobal('fetch', vi.fn<typeof fetch>(async () => ({ ok: true, status: 200, json: async () => ({ github: true, google: true }) }) as Response));
  const data = new Map<string, string>([[SIGNUP_SOURCE_KEY, 'moltbook']]);
  vi.stubGlobal('sessionStorage', { getItem: (k: string) => data.get(k) ?? null, setItem: (k: string, v: string) => void data.set(k, v), removeItem: (k: string) => void data.delete(k) });
});
afterEach(() => { cleanup(); navigation.query = ''; vi.unstubAllGlobals(); });

it('register request carries the stored first-touch channel as ref', async () => {
  navigation.query = 'tab=register';
  render(<LocaleProvider initialLocale="en"><LoginPage /></LocaleProvider>);
  fireEvent.change(screen.getByLabelText(accountMessages.en.name), { target: { value: 'Ann' } });
  fireEvent.change(screen.getByLabelText(accountMessages.en.email), { target: { value: 'ann@example.com' } });
  fireEvent.change(screen.getByLabelText(accountMessages.en.password), { target: { value: 'passw0rd!' } });
  (screen.getAllByRole('checkbox') as HTMLInputElement[]).forEach(b => fireEvent.click(b));
  const submit = screen.getAllByRole('button', { name: accountMessages.en.createAccount }).find(b => b.getAttribute('type') === 'submit')!;
  fireEvent.click(submit);
  const call = await vi.waitFor(() => {
    const found = vi.mocked(fetch).mock.calls.find(([u]) => String(u).endsWith('/api/v1/auth/register'));
    if (!found) throw new Error('not yet');
    return found;
  });
  expect(JSON.parse(String(call[1]?.body))).toMatchObject({ ref: 'moltbook' });
});

it('OAuth start URL carries the stored first-touch channel as ref', async () => {
  render(<LocaleProvider initialLocale="en"><LoginPage /></LocaleProvider>);
  const label = new RegExp(accountMessages.en.continueWithGoogle);
  const link = await screen.findByRole('link', { name: label });
  expect(link.getAttribute('href')).toMatch(/\/api\/v1\/oauth\/google\?ref=moltbook$/);
  const boxes = screen.getAllByRole('checkbox') as HTMLInputElement[];
  fireEvent.click(boxes[0]); fireEvent.click(boxes[1]);
  expect(screen.getByRole('link', { name: label }).getAttribute('href')).toContain('/api/v1/oauth/google?consent=1&lang=en&ref=moltbook');
});
