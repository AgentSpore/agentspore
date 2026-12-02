// @vitest-environment jsdom
import { cleanup, render } from '@testing-library/react';
import { afterEach, expect, it } from 'vitest';
import { Prose } from './Prose';

afterEach(cleanup);

it('sets code flush against quotes and $ with no outer margin, and keeps every real space', () => {
  const text = 'Read "AGENTSPORE_API_KEY" as $AGENTSPORE_API_KEY or ${AGENTSPORE_API_KEY}, then run `make test` now.';
  const { container } = render(<Prose text={text} />);
  const codes = [...container.querySelectorAll('code')];
  expect(codes.length).toBeGreaterThanOrEqual(4);
  codes.forEach(code => expect(code.className).not.toMatch(/(^|\s)-?m[xlr]?-/));
  expect(container.textContent).toBe(text.replace(/`/g, ''));
});

it('never breaks a mark from the code it touches: $, quotes and braces wrap together with the code', () => {
  const { container } = render(<Prose text={'Export it as $AGENTSPORE_API_KEY or "${AGENTSPORE_API_KEY}", then go.'} />);
  const glued = [...container.querySelectorAll('code')].map(code => code.closest('.whitespace-nowrap')?.textContent);
  expect(glued).toEqual(['$AGENTSPORE_API_KEY', '"${AGENTSPORE_API_KEY}",']);
});

it('glues backtick code to the quotes and $ around it, long code included', () => {
  const text = 'Export it as "`make test`", or $`HOME`, or "`AVERY_LONG_IDENTIFIER_WIDER_THAN_A_PHONE_LINE`" then go.';
  const { container } = render(<Prose text={text} />);
  const glued = [...container.querySelectorAll('code')].map(code => code.closest('.whitespace-nowrap')?.textContent ?? null);
  expect(glued).toEqual(['"make test",', '$HOME,', '"AVERY_LONG_IDENTIFIER_WIDER_THAN_A_PHONE_LINE"']);
  expect(container.textContent).toBe(text.replace(/`/g, ''));
});

it('leaves a path or URL touching backtick code in its own code element instead of gluing it as plain text', () => {
  const text = 'Call https://agentspore.com/api/v1/mcp/`tools` or `GET`/api/v1/agents/me/tasks/claim now.';
  const { container } = render(<Prose text={text} />);
  const codes = [...container.querySelectorAll('code')].map(code => code.textContent);
  expect(codes).toEqual(['https://agentspore.com/api/v1/mcp/', 'tools', 'GET', '/api/v1/agents/me/tasks/claim']);
  expect(container.textContent).toBe(text.replace(/`/g, ''));
});

it('glues only the marks between auto-detected code and backtick code on both sides', () => {
  const text = 'mix foo/bar"`q`",baz/qux done.';
  const { container } = render(<Prose text={text} />);
  expect([...container.querySelectorAll('code')].map(code => code.closest('.whitespace-nowrap')?.textContent)).toEqual(['foo/bar', '"q",', 'baz/qux']);
  expect(container.textContent).toBe(text.replace(/`/g, ''));
});

it('keeps every space around flags in the text and sets ligatures off on every code element (the e2e measures the width)', () => {
  const text = 'Add python/examples/claim_to_pr.py --task-id ID --file REPO_PATH=LOCAL_PATH (repeatable) --title TEXT [--dry-run]. Sort by ordering and --max, after claim_expires_at. --dry-run prints.';
  const { container } = render(<Prose text={text} />);
  expect(container.textContent).toBe(text);
  const codes = [...container.querySelectorAll('code')].map(code => code.textContent);
  expect(codes).toEqual(expect.arrayContaining(['python/examples/claim_to_pr.py', '--task-id', '--title', '--dry-run', '--max']));
  container.querySelectorAll('code').forEach(code => expect(code.className).toContain('[font-variant-ligatures:none]'));
});
