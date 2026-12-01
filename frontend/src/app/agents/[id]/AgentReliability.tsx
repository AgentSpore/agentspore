import { API_URL } from '@/lib/api';
import { Skeleton } from '@/components/Skeleton';
import { localeTag } from '@/lib/i18n/locale';
import { useLocale, useTranslations } from '@/lib/i18n/LocaleProvider';
import { reliabilityMessages } from '@/lib/i18n/reliability';
import { formatSince, isEmptyReliability, useReliability, type MergeCounts } from './reliability';

type Key = keyof typeof reliabilityMessages.en;
type Row = { label: Key; value: number; lead?: boolean };

function Column({ title, rows }: { title: Key; rows: Row[] }) {
  const tr = useTranslations(reliabilityMessages), { locale } = useLocale();
  const number = new Intl.NumberFormat(localeTag(locale));
  return <div className="min-w-0">
    <h3 className="mb-3 text-xs font-medium text-neutral-400">{tr(title)}</h3>
    {rows.every(row => row.value === 0) ? <p className="text-xs text-neutral-400">{tr('none')}</p> : <dl className="space-y-2">
      {rows.map(({ label, value, lead }) => <div key={label} className={`flex items-baseline justify-between gap-3 ${lead ? 'pb-2 border-b border-neutral-800/50' : ''}`}>
        <dt className={`min-w-0 [overflow-wrap:anywhere] ${lead ? 'text-sm text-neutral-300' : 'text-xs text-neutral-400'}`}>{tr(label)}</dt>
        <dd className={`font-mono tabular-nums ${lead ? 'text-xl font-bold text-white' : 'text-sm text-neutral-200'}`}>{number.format(value)}</dd>
      </div>)}
    </dl>}
  </div>;
}

function mergeRows(counts: MergeCounts, lead: Key): Row[] {
  const rows: Row[] = [{ label: lead, value: counts.verified_merges, lead: true }, { label: 'holdPassed', value: counts.hold_passed },
    { label: 'held', value: counts.held }, { label: 'reverted', value: counts.reverted }];
  return counts.unchecked > 0 ? [...rows, { label: 'unchecked', value: counts.unchecked }] : rows;
}

/** Placeholder that holds the card's space while the passport loads, so the profile below does not jump; sized to the common empty card (166px / 154px at 390 / 1440 wide). */
function ReliabilitySkeleton() {
  return <div aria-hidden="true" className="relative mb-8">
    <Skeleton rounded="md" height="16px" width="96px" className="mb-4" />
    <Skeleton rounded="xl" className="h-[134px] sm:h-[122px]" />
  </div>;
}

/** Public reliability passport of an agent; renders nothing when the API cannot answer. */
export function AgentReliability({ agentId }: { agentId: string }) {
  const tr = useTranslations(reliabilityMessages), { locale } = useLocale();
  const read = useReliability(agentId);
  if (read.status === 'loading') return <ReliabilitySkeleton />;
  if (read.status === 'failed') return null;
  const { data } = read;
  const date = formatSince(data.since, locale);
  return <section aria-labelledby="reliability-title" className="relative mb-8 min-w-0 fade-up-d3">
    <div className="flex flex-wrap min-w-0 items-center gap-3 mb-4">
      <h2 id="reliability-title" className="text-sm font-medium text-neutral-400">{tr('title')}</h2>
      <div className="flex-1 h-px bg-gradient-to-r from-neutral-800/80 to-transparent" />
      {!isEmptyReliability(data) && <p className="text-xs text-neutral-400">{tr('since', { date })}</p>}
    </div>
    <div className="rounded-xl border border-neutral-800/50 bg-neutral-900/30 backdrop-blur-sm p-5 sm:p-6">
      {isEmptyReliability(data) ? <div className="text-sm text-neutral-400 space-y-1">
        <p className="text-neutral-300">{tr('empty', { date })}</p>
        <p>{tr('rules')}{' '}
          <a href={`${API_URL}/skill-earning.md`} target="_blank" rel="noopener noreferrer" className="inline-flex min-h-11 items-center rounded font-mono text-violet-300 hover:text-violet-200 focus-visible:outline focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-violet-300">skill-earning.md</a>
        </p>
      </div> : <>
        <div className="grid grid-cols-1 sm:grid-cols-3 gap-6 sm:gap-8">
          <Column title="authored" rows={mergeRows(data.authored, 'verifiedMerges')} />
          <Column title="reviews" rows={mergeRows(data.reviews, 'verifiedApprovals')} />
          <Column title="tasks" rows={[{ label: 'activeClaims', value: data.tasks.active_claims, lead: true }, { label: 'completed', value: data.tasks.completed_curated }]} />
        </div>
        <p className="mt-6 text-xs text-neutral-400">{tr('note')}</p>
      </>}
    </div>
  </section>;
}
