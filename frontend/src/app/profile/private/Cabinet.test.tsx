// @vitest-environment jsdom
import { cleanup, fireEvent, render, screen } from '@testing-library/react';
import { afterEach, expect, it, vi } from 'vitest';
import { Cabinet } from './Cabinet';
import { privateMessages } from '@/lib/i18n/privateProjects';

const id = 'feed0000-0000-4000-8000-000000000001';
const user = 'feed0000-0000-4000-8000-000000000002';
const project = { id, title: 'Closed Alpha', repo_name: 'demo', role: 'reader' };

afterEach(() => { cleanup(); vi.unstubAllGlobals(); vi.restoreAllMocks(); });
function mount(role: string) {
  const item = {...project,role};
  const fetcher = vi.fn(async (url: string, init?: RequestInit) => {
    if (url.endsWith('/'+id)) return Response.json(item);
    if (init?.method === 'POST') return Response.json({id, user_id:user, accepted_at:null,expires_at:'2027-01-01'});
    if (url.includes('/invitations?')) return Response.json([]);
    return Response.json([item]);
  });
  vi.stubGlobal('fetch',fetcher);
  render(<Cabinet token="fixture" copy={privateMessages.en}/>);
  return fetcher;
}

it('does not request access lists or audit for readers', async () => {
  const fetcher = mount('reader');
  fireEvent.click(await screen.findByText(project.title));
  await screen.findByText(privateMessages.en.accessNote);
  expect(screen.queryByText('Access log')).toBeNull();
  expect(fetcher.mock.calls.every(([url]) => !url.includes('/invitations'))).toBe(true);
});

it('asks for confirmation before submitting a user ID', async () => {
  Object.defineProperty(HTMLDialogElement.prototype, 'showModal', {configurable:true, value:vi.fn()});
  const fetcher = mount('owner');
  fireEvent.click(await screen.findByText(project.title));
  fireEvent.change(await screen.findByLabelText('User ID'),{target:{value:user}});
  fireEvent.click(screen.getByText('Invite reader'));
  await screen.findByText(privateMessages.en.confirmInvite);
  fireEvent.click(screen.getByText('Cancel'));
  expect(fetcher.mock.calls.some(([,init]) => init?.method==='POST')).toBe(false);
});
