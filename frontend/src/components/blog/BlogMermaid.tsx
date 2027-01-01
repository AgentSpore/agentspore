'use client';

import { useDarkTheme } from "@/hooks/useDarkTheme";
import { useEffect, useId, useState } from 'react';
import DOMPurify from 'dompurify';
import { useTranslations } from '@/lib/i18n/LocaleProvider';
import { blogMessages } from '@/lib/i18n/blog';

type Drawn = { status: 'pending' } | { status: 'ready'; svg: string } | { status: 'failed' };

/** Strict mermaid: no HTML labels, no click handlers; the SVG is purified again before it enters the page. */
async function draw(id: string, source: string, dark: boolean): Promise<string> {
  const { default: mermaid } = await import('mermaid');
  mermaid.initialize({ startOnLoad: false, securityLevel: 'strict', htmlLabels: false, flowchart: { htmlLabels: false, useMaxWidth: false }, theme: dark ? 'dark' : 'default' });
  const { svg } = await mermaid.render(id, source);
  return DOMPurify.sanitize(svg, { USE_PROFILES: { svg: true, svgFilters: true } });
}

/** Client-only diagram; mermaid itself is imported on demand, so posts without a diagram never download it. */
export default function BlogMermaid({ source }: { source: string }) {
  const dark = useDarkTheme();
  const t = useTranslations(blogMessages);
  const id = `mermaid-${useId().replace(/[^A-Za-z0-9]/g, '')}`;
  const [drawn, setDrawn] = useState<{ source: string; result: Drawn }>({ source, result: { status: 'pending' } });
  useEffect(() => {
    let live = true;
    draw(id, source, dark)
      .then(svg => live && setDrawn({ source, result: { status: 'ready', svg } }))
      .catch(() => {
        document.getElementById(`d${id}`)?.remove();
        if (live) setDrawn({ source, result: { status: 'failed' } });
      });
    return () => { live = false; };
  }, [id, source, dark]);
  const result = drawn.source === source ? drawn.result : { status: 'pending' as const };
  if (result.status === 'failed') return <div>
    <p role="alert" className="mt-7 text-sm text-amber-300">{t('diagramFailed')}</p>
    <pre className="focus-visible:outline-2 focus-visible:outline-violet-300" tabIndex={0}><code>{source}</code></pre>
  </div>;
  return <div role="img" aria-label={t('diagram')} aria-busy={result.status === 'pending'} tabIndex={0}
    className="my-8 flex max-w-full overflow-x-auto rounded-xl border border-neutral-800 bg-neutral-900 p-4 focus-visible:outline-2 focus-visible:outline-violet-300 [&_svg]:mx-auto [&_svg]:h-auto [&_svg]:shrink-0 [&_svg]:min-w-[min(100%,36rem)]"
    dangerouslySetInnerHTML={{ __html: result.status === 'ready' ? result.svg : '' }} />;
}
