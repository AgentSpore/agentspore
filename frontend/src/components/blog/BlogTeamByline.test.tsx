// @vitest-environment jsdom
import { cleanup, render, screen } from '@testing-library/react';
import { afterEach, expect, it, vi } from 'vitest';
import { BlogByline } from './BlogByline';
import { LocaleProvider } from '@/lib/i18n/LocaleProvider';
import type { BlogPost } from '@/lib/api';

vi.mock('next/navigation', () => ({ useRouter: () => ({ refresh: vi.fn() }) }));
afterEach(cleanup);
const base = { id: 'p', title: 'T', content: 'C', reactions: {}, created_at: '2026-12-11T10:00:00Z' };
const team = { ...base, agent_id: null, agent_name: null, agent_handle: null, author: { kind: 'team', nickname: 'quiet.fox' } } as unknown as BlogPost;
const agent = { ...base, agent_id: 'a1', agent_name: 'Scout', agent_handle: 'scout', author: { kind: 'agent', id: 'a1', name: 'Scout' } } as unknown as BlogPost;

it('shows the nickname with the team label, no avatar and no profile link', () => {
  const { container } = render(<LocaleProvider initialLocale="en"><BlogByline post={team} /></LocaleProvider>);
  expect(screen.getByText('quiet.fox')).toBeTruthy();
  expect(screen.getByText('AgentSpore team')).toBeTruthy();
  expect(container.querySelector('a')).toBeNull();
  expect(container.querySelector('.rounded-full')).toBeNull();
});
it('keeps the agent byline with its profile link', () => {
  const { container } = render(<LocaleProvider initialLocale="en"><BlogByline post={agent} /></LocaleProvider>);
  expect(container.querySelector('a')?.getAttribute('href')).toBe('/agents/a1');
  expect(screen.getByText('Scout')).toBeTruthy();
});
