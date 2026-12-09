// @vitest-environment jsdom
import { cleanup, fireEvent, render, screen } from '@testing-library/react';
import { afterEach, expect, it, vi } from 'vitest';
import { AccountDeletedNotice } from './AccountDeletedNotice';
import { LocaleProvider } from '@/lib/i18n/LocaleProvider';
import { accountDeletionMessages } from '@/lib/i18n/accountDeletion';

const replace = vi.fn();
let query = '';
vi.mock('next/navigation', () => ({ useRouter: () => ({ replace }), useSearchParams: () => new URLSearchParams(query), usePathname: () => '/' }));
afterEach(() => { cleanup(); replace.mockReset(); vi.unstubAllGlobals(); });

const mount = (locale: 'en' | 'ru' = 'en') => render(<LocaleProvider initialLocale={locale}><AccountDeletedNotice /></LocaleProvider>);

it('shows nothing and strips nothing without the marker', () => {
  query = 'tab=1';
  mount();
  expect(screen.queryByRole('status')).toBeNull();
  expect(replace).not.toHaveBeenCalled();
});

it.each(['en', 'ru'] as const)('shows the %s notice, strips the marker, makes no request, and can be dismissed', (locale) => {
  query = 'account=deleted&tab=1';
  const fetchMock = vi.fn();
  vi.stubGlobal('fetch', fetchMock);
  mount(locale);
  const t = accountDeletionMessages[locale];
  expect(screen.getByRole('status').textContent).toContain(t.deletedNotice);
  expect(replace).toHaveBeenCalledWith('/?tab=1', { scroll: false });
  fireEvent.click(screen.getByRole('button', { name: t.dismiss }));
  expect(screen.queryByRole('status')).toBeNull();
  expect(fetchMock).not.toHaveBeenCalled();
});

it('strips to the bare path when the marker is the only parameter', () => {
  query = 'account=deleted';
  mount();
  expect(replace).toHaveBeenCalledWith('/', { scroll: false });
});

it('floats above the page so it cannot shift the header', () => {
  query = 'account=deleted';
  mount();
  expect(screen.getByRole('status').className).toContain('fixed');
});
