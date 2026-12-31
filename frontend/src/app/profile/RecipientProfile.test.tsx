// @vitest-environment jsdom
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { afterEach, expect, it, vi } from 'vitest';
import { LocaleProvider } from '@/lib/i18n/LocaleProvider';
import { RecipientProfile } from './RecipientProfile';

vi.mock('next/navigation', () => ({ useRouter: () => ({ refresh: vi.fn() }) }));
const profile = {
  country: 'FR', kind: 'individual', version: 7,
  agents: ['Alpha', 'Delta'].map((name, i) => ({
    id: String(i), name, selected: !i, ASPORE: i ? 'not_selected' : 'eligible_preview',
    USDT: i ? 'not_selected' : 'policy_required',
  })),
};
function setup() {
  const request = vi.fn().mockResolvedValueOnce(Response.json(profile));
  vi.stubGlobal('fetch', request);
  render(<RecipientProfile token="synthetic" />);
  return request;
}
afterEach(() => { cleanup(); vi.unstubAllGlobals(); });

it('sends only selected agents and profile fields, hiding obsolete decisions during edits', async () => {
  const request = setup();
  const second = await screen.findByRole('checkbox', { name: 'Delta' });
  expect(screen.getByText('Eligible in preview')).toBeTruthy();
  fireEvent.click(second);
  expect(screen.queryByText('Eligible in preview')).toBeNull();
  request.mockResolvedValueOnce(Response.json({ ...profile, version: 8,
    agents: profile.agents.map(a => ({ ...a, selected: true, ASPORE: 'verification_required', USDT: 'verification_required' })) }));
  fireEvent.click(screen.getByRole('button', { name: 'Save profile' }));
  await screen.findByText('Profile saved.');
  expect(request).toHaveBeenCalledTimes(2);
  const [url, options] = request.mock.calls[1];
  expect(url).toMatch(/\/api\/v1\/users\/me\/recipient-profile$/);
  expect(options).toMatchObject({ method: 'PUT', cache: 'no-store', headers: { Authorization: 'Bearer synthetic' } });
  expect(JSON.parse(options.body)).toEqual({ version: 7, kind: 'individual', country: 'FR', agent_ids: ['0', '1'] });
  expect(screen.getAllByText('Verification needed')).toHaveLength(4);
});

it('confirms deletion and reloads a stale version without retrying the write', async () => {
  const request = setup();
  fireEvent.click(await screen.findByRole('button', { name: 'Remove profile' }));
  expect(request).toHaveBeenCalledTimes(1);
  request.mockResolvedValueOnce(new Response(null, { status: 409 }));
  fireEvent.click(screen.getByRole('button', { name: 'Confirm removal' }));
  const reload = await screen.findByRole('button', { name: 'Reload profile' });
  expect(request.mock.calls[1][0]).toMatch(/recipient-profile\?version=7$/);
  expect(request.mock.calls[1][1].method).toBe('DELETE');
  expect(screen.queryByRole('checkbox')).toBeNull();
  request.mockResolvedValueOnce(Response.json({ ...profile, agents: [] }));
  fireEvent.click(reload);
  await screen.findByText('No agents linked to this account.');
  expect(request.mock.calls[2][1].method).toBe('GET');
});

it('hides the panel when the pilot is unavailable', async () => {
  const request = vi.fn().mockResolvedValue(new Response(null, { status: 404 }));
  vi.stubGlobal('fetch', request);
  const { container } = render(<RecipientProfile token="synthetic" />);
  await waitFor(() => expect(container.textContent).toBe(''));
  expect(request).toHaveBeenCalledTimes(1);
});

it('offers a Russian retry without displaying raw error details', async () => {
  const request = vi.fn().mockResolvedValueOnce(new Response('private failure', { status: 500 }))
    .mockResolvedValueOnce(Response.json(profile));
  vi.stubGlobal('fetch', request);
  render(<LocaleProvider initialLocale="ru"><RecipientProfile token="synthetic" /></LocaleProvider>);
  fireEvent.click(await screen.findByText('Повторить'));
  expect(screen.queryByText('private failure')).toBeNull();
  await screen.findByText('Профиль получателя');
  expect(await screen.findByText('Проверка пройдена')).toBeTruthy();
});
