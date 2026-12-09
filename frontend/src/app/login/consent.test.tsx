// @vitest-environment jsdom
import { cleanup, fireEvent, render, screen } from '@testing-library/react';
import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import LoginPage from './page';
import { LocaleProvider } from '@/lib/i18n/LocaleProvider';
import { accountMessages } from '@/lib/i18n/account';
import { AUTH_FLOW_MESSAGES } from '@/lib/i18n/authFlow';

const navigation = vi.hoisted(() => ({ query: '' }));
vi.mock('next/navigation', () => ({ useSearchParams: () => new URLSearchParams(navigation.query), useRouter: () => ({ refresh: vi.fn() }), usePathname: () => '/login' }));
vi.mock('@/components/Toast', () => ({ useToast: () => ({ error: vi.fn(), info: vi.fn() }) }));

beforeEach(() => {
  vi.stubGlobal('fetch', vi.fn<typeof fetch>(async () => ({ ok: true, status: 200, json: async () => ({ github: true, google: true }) }) as Response));
});
afterEach(() => { cleanup(); navigation.query = ''; vi.unstubAllGlobals(); });

const boxes = () => screen.getAllByRole('checkbox') as HTMLInputElement[];

it.each(['en', 'ru'] as const)('register submit stays disabled until the two required boxes are ticked in %s', locale => {
  navigation.query = 'tab=register';
  render(<LocaleProvider initialLocale={locale}><LoginPage /></LocaleProvider>);
  const submit = screen.getAllByRole('button', { name: accountMessages[locale].createAccount }).find(b => b.getAttribute('type') === 'submit') as HTMLButtonElement;
  expect(boxes().map(b => b.checked)).toEqual([false, false, false]);
  expect(submit.disabled).toBe(true);
  fireEvent.click(boxes()[0]);
  expect(submit.disabled).toBe(true);
  fireEvent.click(boxes()[1]);
  expect(submit.disabled).toBe(false);
  const links = screen.getAllByRole('link').map(a => a.getAttribute('href'));
  expect(links).toContain('/terms');
  expect(links).toContain('/consent/processing');
});

it('register request carries both flags and the language', async () => {
  navigation.query = 'tab=register';
  render(<LocaleProvider initialLocale="ru"><LoginPage /></LocaleProvider>);
  fireEvent.change(screen.getByLabelText(accountMessages.ru.name), { target: { value: 'Ann' } });
  fireEvent.change(screen.getByLabelText(accountMessages.ru.email), { target: { value: 'ann@example.com' } });
  fireEvent.change(screen.getByLabelText(accountMessages.ru.password), { target: { value: 'passw0rd!' } });
  boxes().forEach(b => fireEvent.click(b));
  const submit = screen.getAllByRole('button', { name: accountMessages.ru.createAccount }).find(b => b.getAttribute('type') === 'submit')!;
  fireEvent.click(submit);
  const call = await vi.waitFor(() => {
    const found = vi.mocked(fetch).mock.calls.find(([u]) => String(u).endsWith('/api/v1/auth/register'));
    if (!found) throw new Error('not yet');
    return found;
  });
  expect(JSON.parse(String(call[1]?.body))).toMatchObject({ accept_terms: true, accept_processing: true, accept_publication: true, lang: 'ru' });
});

it.each(['en', 'ru'] as const)('OAuth buttons are always enabled; the consent flag follows the boxes in %s', async locale => {
  render(<LocaleProvider initialLocale={locale}><LoginPage /></LocaleProvider>);
  const label = new RegExp(accountMessages[locale].continueWithGoogle);
  const plain = await screen.findByRole('link', { name: label });
  expect(plain.getAttribute('href')).toMatch(/\/api\/v1\/oauth\/google$/);
  fireEvent.click(boxes()[0]);
  expect(screen.getByRole('link', { name: label }).getAttribute('href')).toMatch(/\/oauth\/google$/);
  fireEvent.click(boxes()[1]);
  expect(screen.getByRole('link', { name: label }).getAttribute('href')).toContain(`/api/v1/oauth/google?consent=1&lang=${locale}`);
});

it('shows the consent error returned by the OAuth callback', () => {
  navigation.query = 'error=consent_required';
  render(<LocaleProvider initialLocale="en"><LoginPage /></LocaleProvider>);
  expect(screen.getByRole('alert').textContent).toContain(AUTH_FLOW_MESSAGES.en.consentRequiredError);
});

it('publication stays optional: submit unlocks without it and the flag is false', async () => {
  navigation.query = 'tab=register';
  render(<LocaleProvider initialLocale="en"><LoginPage /></LocaleProvider>);
  fireEvent.click(boxes()[0]); fireEvent.click(boxes()[1]);
  const submit = screen.getAllByRole('button', { name: accountMessages.en.createAccount }).find(b => b.getAttribute('type') === 'submit') as HTMLButtonElement;
  expect(submit.disabled).toBe(false);
  expect(boxes()[2].checked).toBe(false);
  expect(screen.getAllByRole('link').map(a => a.getAttribute('href'))).toContain('/consent/publication');
});

it('OAuth start URL adds publication=1 only when the third box is ticked', async () => {
  render(<LocaleProvider initialLocale="en"><LoginPage /></LocaleProvider>);
  const label = new RegExp(accountMessages.en.continueWithGoogle);
  await screen.findByRole('link', { name: label });
  fireEvent.click(boxes()[0]); fireEvent.click(boxes()[1]);
  expect(screen.getByRole('link', { name: label }).getAttribute('href')).not.toContain('publication');
  fireEvent.click(boxes()[2]);
  expect(screen.getByRole('link', { name: label }).getAttribute('href')).toContain('/api/v1/oauth/google?consent=1&lang=en&publication=1');
});

it.each(['en', 'ru'] as const)('a visible hint explains the disabled submit and goes away once ticked in %s', locale => {
  navigation.query = 'tab=register';
  render(<LocaleProvider initialLocale={locale}><LoginPage /></LocaleProvider>);
  const submit = screen.getAllByRole('button', { name: accountMessages[locale].createAccount }).find(b => b.getAttribute('type') === 'submit') as HTMLButtonElement;
  const hint = screen.getByText(AUTH_FLOW_MESSAGES[locale].consentRegisterHint);
  expect(submit.getAttribute('aria-describedby')).toBe(hint.id);
  expect(hint.textContent).not.toContain('\u2014');
  expect(hint.compareDocumentPosition(submit) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
  fireEvent.click(boxes()[0]);
  fireEvent.click(boxes()[1]);
  expect(screen.queryByText(AUTH_FLOW_MESSAGES[locale].consentRegisterHint)).toBeNull();
  expect(submit.hasAttribute('aria-describedby')).toBe(false);
});

it.each(['en', 'ru'] as const)('processing and publication links have distinct descriptive names in %s', locale => {
  navigation.query = 'tab=register';
  render(<LocaleProvider initialLocale={locale}><LoginPage /></LocaleProvider>);
  const t = AUTH_FLOW_MESSAGES[locale];
  expect(screen.getByRole('link', { name: t.consentProcessingLink }).getAttribute('href')).toBe('/consent/processing');
  expect(screen.getByRole('link', { name: t.consentPublicationLink }).getAttribute('href')).toBe('/consent/publication');
  expect(t.consentProcessingLink).not.toBe(t.consentPublicationLink);
});
