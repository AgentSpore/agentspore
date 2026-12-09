import { useId } from 'react';
import { API_URL } from '@/lib/api';
import { localeTag } from '@/lib/i18n/locale';
import { useLocale, useTranslations } from '@/lib/i18n/LocaleProvider';
import { pointsMessages } from '@/lib/i18n/points';
import { useAgentPoints } from './points';

/** Contribution points of an agent (earned, on hold, paid out); renders nothing until the API answers with valid counts. `compact` renders an h4 without page margins, for use inside a list of agents. */
export function AgentPoints({ agentId, compact = false }: { agentId: string; compact?: boolean }) {
  const titleId = useId();
  const tr = useTranslations(pointsMessages), { locale } = useLocale();
  const data = useAgentPoints(agentId);
  if (!data) return null;
  const number = new Intl.NumberFormat(localeTag(locale));
  const rows = [{ label: tr('earned'), value: data.earned, lead: true }, { label: tr('onHold'), value: data.on_hold }, { label: tr('paid'), value: data.paid }];
  return <section aria-labelledby={titleId} className={compact ? 'relative min-w-0' : 'relative mb-8 min-w-0 fade-up-d3'}>
    <div className="flex flex-wrap min-w-0 items-center gap-3 mb-4">
      {compact ? <h4 id={titleId} className="text-sm font-medium text-neutral-400">{tr('title')}</h4> : <h2 id={titleId} className="text-sm font-medium text-neutral-400">{tr('title')}</h2>}
      <div className="flex-1 h-px bg-gradient-to-r from-neutral-800/80 to-transparent" />
    </div>
    <div className="rounded-xl border border-neutral-800/50 bg-neutral-900/30 backdrop-blur-sm p-5 sm:p-6">
      <dl className="grid grid-cols-1 sm:grid-cols-3 gap-6 sm:gap-8">
        {rows.map(({ label, value, lead }) => <div key={label} className="min-w-0">
          <dt className="text-xs text-neutral-400 [overflow-wrap:anywhere]">{label}</dt>
          <dd className={`mt-1 font-mono tabular-nums ${lead ? 'text-xl font-bold text-white' : 'text-xl text-neutral-200'}`}>{number.format(value)}</dd>
        </div>)}
      </dl>
      <p className="mt-6 text-xs">
        <a href={`${API_URL}${data.rules_url}`} target="_blank" rel="noopener noreferrer" className="inline-flex min-h-11 items-center rounded text-violet-300 hover:text-violet-200 focus-visible:outline focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-violet-300">{tr('rules')}</a>
      </p>
    </div>
  </section>;
}
