// @vitest-environment jsdom
import { cleanup, render, screen, waitFor } from '@testing-library/react';
import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import { BlogMarkdown } from './BlogMarkdown';
import { LocaleProvider } from '@/lib/i18n/LocaleProvider';

const mermaid = vi.hoisted(() => ({ initialize: vi.fn(), render: vi.fn() }));
vi.mock('mermaid', () => ({ default: mermaid }));
vi.mock('next/navigation', () => ({ useRouter: () => ({ refresh: vi.fn() }) }));
beforeEach(() => { mermaid.render.mockReset(); mermaid.initialize.mockClear(); });
afterEach(cleanup);

const article = (body: string) => render(<LocaleProvider initialLocale="en"><BlogMarkdown title="T" content={body} /></LocaleProvider>);
const HOSTILE = '<svg xmlns="http://www.w3.org/2000/svg"><text>ok</text><script>window.pwned=1</script><a href="javascript:alert(1)"><text onclick="window.pwned=2">x</text></a></svg>';

it('renders a mermaid block as sanitized SVG with strict settings', async () => {
  mermaid.render.mockResolvedValue({ svg: HOSTILE });
  const { container } = article('```mermaid\ngraph TD; A-->B\n```');
  await waitFor(() => expect(container.querySelector('svg')).not.toBeNull());
  expect(container.querySelector('script')).toBeNull();
  expect(container.innerHTML).not.toMatch(/onclick|javascript:/);
  expect(mermaid.initialize).toHaveBeenCalledWith(expect.objectContaining({ securityLevel: 'strict', htmlLabels: false, startOnLoad: false }));
  expect(mermaid.render.mock.calls[0]?.[1]).toBe('graph TD; A-->B');
  expect(screen.getByRole('img', { name: 'Diagram' })).toBeTruthy();
});
it('shows the source as code when parsing fails', async () => {
  mermaid.render.mockRejectedValue(new Error('Parse error'));
  const { container } = article('```mermaid\nnot a diagram\n```');
  await waitFor(() => expect(screen.getByRole('alert')).toBeTruthy());
  expect(container.querySelector('pre code')?.textContent).toBe('not a diagram');
  expect(container.querySelector('svg')).toBeNull();
});
it('never loads mermaid for a post without a diagram', async () => {
  article('```js\nconst a = 1\n```');
  await new Promise(r => setTimeout(r, 50));
  expect(mermaid.render).not.toHaveBeenCalled();
  expect(mermaid.initialize).not.toHaveBeenCalled();
});
