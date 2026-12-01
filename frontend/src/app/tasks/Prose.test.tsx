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
