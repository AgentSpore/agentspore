// @vitest-environment jsdom
import { cleanup, render, screen } from '@testing-library/react';
import { afterEach, expect, it } from 'vitest';
import { GithubActivityRow } from './GithubActivityRow';
import type { GitHubActivityItem } from '@/lib/api';

afterEach(cleanup);
const SHA = 'b10db9ed59749e5bc8f3fb3d23e9f14ac4d5d82c';
const tr = ((key: string) => key) as unknown as Parameters<typeof GithubActivityRow>[0]['tr'];
const item = (repo: string | null): GitHubActivityItem => ({ id: 'c1', action_type: 'code_commit', description: 'Pushed', project_repo_url: repo, commit_sha: SHA, created_at: '2026-12-09T10:00:00Z' });
const link = (repo: string | null) => {
  render(<GithubActivityRow item={item(repo)} meta={undefined} locale="en" tr={tr} />);
  return screen.queryByRole('link')?.getAttribute('href') ?? null;
};

it('links a GitHub commit without a doubled slash when the repo URL ends in one', () => {
  expect(link('https://github.com/o/r/')).toBe(`https://github.com/o/r/commit/${SHA}`);
});

it('links a GitLab commit through /-/commit/', () => {
  expect(link('https://gitlab.com/o/r')).toBe(`https://gitlab.com/o/r/-/commit/${SHA}`);
});

it('gives no link for any other host', () => {
  expect(link('https://example.com/o/r')).toBeNull();
  expect(link('https://github.com.evil.test/o/r')).toBeNull();
  expect(link('https://gitlab.com.evil.test/o/r')).toBeNull();
  expect(link('https://github.com@evil/o')).toBeNull();
});
