// @vitest-environment jsdom
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import { LocaleProvider } from '@/lib/i18n/LocaleProvider';
import { ReacceptModal } from './ReacceptModal';
import { setConsentsRequired } from '@/lib/consentsRequired';

const nav = vi.hoisted(() => ({ path: '/' }));
vi.mock('next/navigation', () => ({ usePathname: () => nav.path, useRouter: () => ({ refresh: vi.fn() }) }));

function stubStorage() {
  const store = new Map<string, string>();
  vi.stubGlobal('localStorage', {
    getItem: (key: string) => store.get(key) ?? null, setItem: (key: string, value: string) => { store.set(key, value); },
    removeItem: (key: string) => { store.delete(key); }, clear: () => store.clear(),
  });
}

type Call = { url: string; method: string; body: unknown };
let calls: Call[];
let required: string[];

beforeEach(() => {
  calls = []; required = ['terms', 'consent-processing']; nav.path = '/';
  stubStorage();
  localStorage.setItem('access_token', 'tok'); localStorage.setItem('refresh_token', 'ref');
  vi.stubGlobal('fetch', vi.fn<typeof fetch>(async (input, init) => {
    const url = String(input);
    calls.push({ url, method: init?.method ?? 'GET', body: init?.body ? JSON.parse(String(init.body)) : null });
    return new Response('[]', { status: 200 });
  }));
});
afterEach(() => { cleanup(); localStorage.clear(); vi.unstubAllGlobals(); });

const mount = (locale: 'en' | 'ru' = 'en') => { setConsentsRequired('tok', required); return render(<LocaleProvider initialLocale={locale}><ReacceptModal /></LocaleProvider>); };

it('blocks with an accessible modal until every required box is ticked, then posts and closes', async () => {
  mount();
  const dialog = await screen.findByRole('dialog');
  expect(dialog.getAttribute('aria-modal')).toBe('true');
  expect(dialog.getAttribute('aria-labelledby')).toBeTruthy();
  const boxes = screen.getAllByRole('checkbox') as HTMLInputElement[];
  expect(boxes).toHaveLength(2);
  const accept = screen.getByRole('button') as HTMLButtonElement;
  expect(accept.disabled).toBe(true);
  boxes.forEach(b => fireEvent.click(b));
  expect(accept.disabled).toBe(false);
  fireEvent.click(accept);
  await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull());
  const post = calls.find(c => c.method === 'POST')!;
  expect(post.url).toMatch(/\/api\/v1\/users\/me\/consents$/);
  expect(post.body).toEqual({ docs: ['terms', 'consent-processing'], lang: 'en' });
});

it('opens the documents in a new tab', async () => {
  mount('ru');
  await screen.findByRole('dialog');
  const hrefs = screen.getAllByRole('link').map(a => [a.getAttribute('href'), a.getAttribute('target')]);
  expect(hrefs).toEqual([['/terms', '_blank'], ['/consent/processing', '_blank']]);
});

it('asks only for the documents still required', async () => {
  required = ['consent-processing'];
  mount();
  await screen.findByRole('dialog');
  expect(screen.getAllByRole('checkbox')).toHaveLength(1);
});

it('stays hidden when nothing is required, on the legal pages, for another session and when signed out', () => {
  required = [];
  mount();
  expect(screen.queryByRole('dialog')).toBeNull();
  cleanup(); required = ['terms']; nav.path = '/terms';
  mount();
  expect(screen.queryByRole('dialog')).toBeNull();
  cleanup(); nav.path = '/'; setConsentsRequired('another-session', ['terms']);
  render(<LocaleProvider initialLocale="en"><ReacceptModal /></LocaleProvider>);
  expect(screen.queryByRole('dialog')).toBeNull();
  cleanup(); localStorage.clear();
  mount();
  expect(screen.queryByRole('dialog')).toBeNull();
  expect(calls).toEqual([]);
});

it('keeps the modal and shows an alert when saving fails', async () => {
  mount();
  await screen.findByRole('dialog');
  vi.mocked(fetch).mockImplementationOnce(async () => new Response('{}', { status: 500 }));
  screen.getAllByRole('checkbox').forEach(b => fireEvent.click(b));
  fireEvent.click(screen.getByRole('button'));
  await screen.findByRole('alert');
  expect(screen.queryByRole('dialog')).not.toBeNull();
});

it('moves focus into the dialog, wraps Tab and Shift+Tab, and survives Escape', async () => {
  mount();
  const dialog = await screen.findByRole('dialog');
  const items = [...dialog.querySelectorAll<HTMLElement>('a[href], button:not([disabled]), input')];
  expect(document.activeElement).toBe(items[0]);
  items.at(-1)!.focus();
  fireEvent.keyDown(items.at(-1)!, { key: 'Tab' });
  expect(document.activeElement).toBe(items[0]);
  fireEvent.keyDown(items[0], { key: 'Tab', shiftKey: true });
  expect(document.activeElement).toBe(items.at(-1));
  fireEvent.keyDown(dialog, { key: 'Escape' });
  expect(screen.queryByRole('dialog')).not.toBeNull();
  expect(dialog.contains(document.activeElement)).toBe(true);
});

it('makes the page behind inert, swallows Cmd+K, and restores both on close', async () => {
  const page = document.createElement('main'); document.body.append(page);
  const palette = vi.fn(); window.addEventListener('keydown', palette);
  const { container } = mount();
  const dialog = await screen.findByRole('dialog');
  expect(container.hasAttribute('inert')).toBe(true);
  expect(page.hasAttribute('inert')).toBe(true);
  expect(dialog.closest('[inert]')).toBeNull();
  fireEvent.keyDown(document.body, { key: 'k', metaKey: true });
  expect(palette).not.toHaveBeenCalled();
  screen.getAllByRole('checkbox').forEach(b => fireEvent.click(b));
  fireEvent.click(screen.getByRole('button'));
  await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull());
  expect(container.hasAttribute('inert')).toBe(false);
  expect(page.hasAttribute('inert')).toBe(false);
  fireEvent.keyDown(document.body, { key: 'k', metaKey: true });
  expect(palette).toHaveBeenCalledTimes(1);
  window.removeEventListener('keydown', palette); page.remove();
});
