import { useEffect, useRef, useState } from 'react';
import { useTranslations } from '@/lib/i18n/LocaleProvider';
import { recipientMessages } from '@/lib/i18n/recipientProfile';
import { adminMessages } from '@/lib/i18n/recipientAdmin';
import { uuid, write, type Notice, type Review, type Target } from './reviews';

type Props = {
  token: string; target: Target; review: Review; finish: (result?: Notice) => void;
};

const inputClass = 'mt-1 block h-11 w-full rounded-md border border-neutral-600 bg-neutral-950 px-3 text-white';

function utc(value: string) {
  return new Date(value).toISOString().slice(0, 16).replace('T', ' ') + ' UTC';
}

function Scope({ target, review }: Pick<Props, 'target' | 'review'>) {
  const tr = useTranslations(adminMessages);
  const label = useTranslations(recipientMessages);
  const fields = [
    [tr('agent'), target.item.agent_id], [tr('binding'), review.binding_id],
    [tr('wallet'), review.bound_at ? utc(review.bound_at) : tr('missing')], [tr('checked'), utc(review.checked_at)],
  ];
  if (review.expires_at) fields.push([tr('expires'), utc(review.expires_at)]);
  return <section className="space-y-3">
    <h2 className="text-xl font-semibold text-white [overflow-wrap:anywhere]">
      <bdi>{target.item.name}</bdi> · {review.asset}
    </h2>
    <p>{review.country} · {label(review.kind)} · <span className="text-violet-200">{label(review.status)}</span></p>
    <dl className="grid gap-3 sm:grid-cols-2">
      {fields.map(([title, value]) => <div key={title}>
        <dt className="text-neutral-400">{title}</dt>
        <dd className="mt-1 font-mono text-xs [overflow-wrap:anywhere]">{value}</dd>
      </div>)}
    </dl>
  </section>;
}

function Verdict({ status, choose }: { status: Review['status']; choose: (value: boolean) => void }) {
  const tr = useTranslations(adminMessages);
  const blocked = status === 'wallet_paused' || status === 'wallet_missing';
  return <fieldset className="flex flex-wrap gap-4">
    <legend className="font-semibold">{tr('decision')}</legend>
    {(['approve', 'deny'] as const).map(key =>
      <label key={key} className="flex min-h-11 items-center gap-2 has-disabled:text-neutral-400">
        <input type="radio" name="verdict" required disabled={blocked && key === 'approve'}
          className="size-4 accent-violet-400" onChange={() => choose(key === 'approve')} />
        {tr(key)}
      </label>)}
  </fieldset>;
}

export function DecisionForm({ token, target, review, finish }: Props) {
  const tr = useTranslations(adminMessages);
  const [approved, choose] = useState<boolean | null>(null);
  const manual = review.review_method === 'manual';
  const [reference, enter] = useState('');
  const [days, setDays] = useState(7);
  const [confirmed, confirm] = useState(false);
  const [busy, setBusy] = useState(false);
  const lock = useRef<AbortController | null>(null);
  useEffect(() => () => lock.current?.abort(), []);
  const expires = new Date(Date.parse(review.checked_at) + days * 86_400_000).toISOString();
  const ready = confirmed && uuid.test(reference) && approved !== null;

  async function submit() {
    if (!ready || lock.current || approved === null) return;
    const controller = new AbortController();
    lock.current = controller;
    setBusy(true);
    const result = await write(token, target, review,
      { evidence_ref: reference, approved, expires_at: expires }, controller.signal);
    if (!controller.signal.aborted) finish(result);
  }

  return <form autoComplete="off" className="rounded-xl border border-neutral-700 bg-neutral-900 p-4 sm:p-6"
    onSubmit={event => { event.preventDefault(); void submit(); }}>
    <Scope target={target} review={review} />
    <fieldset disabled={busy} className="mt-5 min-w-0 space-y-4 border-t border-neutral-700 pt-4">
      <Verdict status={review.status} choose={choose} />
      <div className="grid gap-3 sm:grid-cols-[2fr_1fr]">
        <div>
          <label>{tr(manual ? 'manualEvidence' : 'evidence')}
            <input className={inputClass + ' font-mono text-xs sm:text-sm'} value={reference} onChange={e => enter(e.target.value)}
              aria-describedby="ref-hint" required maxLength={36} spellCheck={false} autoComplete="off" />
          </label>
          <p id="ref-hint" className="mt-1 text-xs text-neutral-300">{tr(manual ? 'manualHint' : 'hint')}</p>
        </div>
        <label>{tr('duration')}
          <select className={inputClass} value={days} onChange={e => setDays(Number(e.target.value))}>
            {(manual ? [1, 7] : [1, 7, 14, 30]).map(n => <option value={n} key={n}>{n}</option>)}
          </select>
          <span className="mt-1 block text-xs text-neutral-300">{tr('until')} {utc(expires)}</span>
        </label>
      </div>
      <label className="flex min-h-11 items-start gap-3">
        <input type="checkbox" className="mt-0.5 size-4 shrink-0 accent-violet-400" checked={confirmed}
          onChange={e => confirm(e.target.checked)} required />
        {tr(manual ? 'manualConfirm' : 'confirm')}
      </label>
      <div className="flex flex-wrap gap-3">
        <button type="submit" disabled={!ready || busy}
          className="min-h-11 rounded-lg bg-violet-600 px-4 font-medium text-white disabled:opacity-50">
          {tr(busy ? 'saving' : 'submit')}
        </button>
        <button type="button" className="min-h-11 px-2 text-violet-200" onClick={() => finish()}>{tr('back')}</button>
      </div>
    </fieldset>
  </form>;
}
