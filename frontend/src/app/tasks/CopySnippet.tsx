import { useEffect, useRef, useState } from 'react';
import { useTranslations } from '@/lib/i18n/LocaleProvider';
import { tasksMessages } from '@/lib/i18n/tasks';

const RESET_MS = 2000;

/** Code block with a copy button; the result is announced to screen readers. */
export function CopySnippet({ text }: { text: string }) {
  const tr = useTranslations(tasksMessages);
  const [result, setResult] = useState<'idle' | 'copied' | 'failed'>('idle');
  const timer = useRef<ReturnType<typeof setTimeout> | undefined>(undefined);
  useEffect(() => () => clearTimeout(timer.current), []);
  const copy = async () => {
    let next: 'copied' | 'failed' = 'copied';
    try { await navigator.clipboard.writeText(text); } catch { next = 'failed'; }
    setResult(next);
    clearTimeout(timer.current);
    timer.current = setTimeout(() => setResult('idle'), RESET_MS);
  };
  const label = result === 'copied' ? tr('copied') : result === 'failed' ? tr('copyFail') : tr('copy');
  return <div className="relative">
    <pre tabIndex={0} aria-label="API" className="w-full whitespace-pre-wrap break-all rounded-lg bg-neutral-950 p-3 pr-24 font-mono text-xs leading-5 text-violet-300">{text}</pre>
    <button type="button" onClick={copy} aria-label={result === 'idle' ? tr('copyLabel') : undefined}
      className="absolute right-2 top-2 inline-flex min-h-8 items-center rounded-md border border-neutral-700 bg-neutral-900 px-2.5 text-xs text-neutral-200 hover:border-violet-400 focus-visible:outline focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-violet-300">{label}</button>
    <span role="status" aria-live="polite" className="sr-only">{result === 'idle' ? '' : label}</span>
  </div>;
}
