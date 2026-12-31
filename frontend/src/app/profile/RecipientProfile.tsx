'use client';

import { useEffect, useRef, useState } from 'react';
import { useLocale, useTranslations } from '@/lib/i18n/LocaleProvider';
import { recipientMessages } from '@/lib/i18n/recipientProfile';
import type { ProfileUser } from './useProfileRead';
import { countries, kinds, requestProfile, type Agent, type Draft, type Profile } from './recipientProfileApi';

const action = 'min-h-11 rounded-lg px-4 font-medium disabled:opacity-50';
const select = 'mt-1 block min-h-11 w-full rounded-lg border border-neutral-600 bg-neutral-950 px-3 text-white';

function Decisions({ agent }: { agent: Agent }) {
  const tr = useTranslations(recipientMessages);
  return <dl className="mt-1 grid gap-2 pl-7 sm:grid-cols-2">
    {(['ASPORE', 'USDT'] as const).map(asset => <div key={asset} className="flex flex-wrap gap-x-2">
      <dt className="font-medium text-neutral-300">{asset}</dt>
      <dd className={agent[asset] === 'eligible_preview' ? 'text-emerald-300' : 'text-amber-200'}>
        {tr(agent[asset])}
      </dd>
    </div>)}
  </dl>;
}

type EditorProps = { data: Profile; pending: boolean; submit: (value: Draft | number) => void };

function changed(data: Profile, country: string, kind: string, ids: string[]) {
  return country !== (data.country ?? '') || kind !== (data.kind ?? '')
    || data.agents.some(a => a.selected !== ids.includes(a.id));
}

function canSave(dirty: boolean, country: string, kind: string, count: number) {
  return dirty && country && kind && count <= 100;
}

function Editor({ data, pending, submit }: EditorProps) {
  const tr = useTranslations(recipientMessages);
  const { locale } = useLocale();
  const [country, setCountry] = useState(data.country ?? '');
  const [kind, setKind] = useState(data.kind ?? '');
  const [ids, setIds] = useState(() => data.agents.filter(a => a.selected).map(a => a.id));
  const [confirm, setConfirm] = useState(false);
  const dirty = changed(data, country, kind, ids);
  const ready = canSave(dirty, country, kind, ids.length);

  return <form onSubmit={event => {
    event.preventDefault();
    if (ready && !pending && !confirm) submit({ version: data.version, country, kind, agent_ids: ids });
  }}>
    <fieldset disabled={pending || confirm} className="min-w-0 space-y-4">
      <div className="grid gap-3 sm:grid-cols-2">
        <label className="min-w-0">{tr('country')}
          <select className={select} value={country} required onChange={e => setCountry(e.target.value)}>
            <option value="">{tr('choose')}</option>
            {countries(locale).map(c => <option value={c.code} key={c.code}>{c.name}</option>)}
          </select>
        </label>
        <label className="min-w-0">{tr('kind')}
          <select className={select} value={kind} required onChange={e => setKind(e.target.value)}>
            <option value="">{tr('choose')}</option>
            {kinds.map(k => <option value={k} key={k}>{tr(k)}</option>)}
          </select>
        </label>
      </div>
      <fieldset className="min-w-0 divide-y divide-neutral-800">
        <legend className="font-semibold text-white">{tr('agents')} · {ids.length}/{data.agents.length}</legend>
        {!data.agents.length && <p className="mt-2">{tr('empty')}</p>}
        {data.agents.map(agent => <div key={agent.id} className="py-2">
          <label className="flex min-h-11 cursor-pointer items-center gap-3 text-white">
            <input type="checkbox" className="size-4 shrink-0 accent-violet-400" checked={ids.includes(agent.id)}
              onChange={e => setIds(e.target.checked ? [...ids, agent.id] : ids.filter(id => id !== agent.id))} />
            <bdi className="[overflow-wrap:anywhere]">{agent.name}</bdi>
          </label>
          {!dirty && agent.selected && <Decisions agent={agent} />}
        </div>)}
      </fieldset>
      <p className="text-neutral-300">{tr(ids.length > 100 ? 'limit' : 'info')}</p>
      <div className="flex flex-wrap gap-2">
        <button type="submit" className={action + ' bg-violet-600 text-white'} disabled={!ready}>
          {tr(pending ? 'saving' : 'save')}
        </button>
        {data.country && <button type="button" className={action + ' text-red-300'} onClick={() => setConfirm(true)}>
          {tr('remove')}
        </button>}
      </div>
    </fieldset>
    {confirm && <div className="mt-3 space-y-2 rounded-lg border border-red-400/40 p-3">
      <p>{tr('deleting')}</p>
      <button type="button" className={action + ' text-red-300'} disabled={pending}
        onClick={() => submit(data.version)}>{tr('confirm')}</button>
      <button type="button" className={action} disabled={pending} onClick={() => setConfirm(false)}>{tr('cancel')}</button>
    </div>}
  </form>;
}

type Result = Awaited<ReturnType<typeof requestProfile>>;
export function RecipientProfile({ token }: { token: string }) {
  const tr = useTranslations(recipientMessages);
  const [result, setResult] = useState<Result | null>(null);
  const [busy, setBusy] = useState(false);
  const [notice, setNotice] = useState<'removed' | 'saved' | null>(null);
  const [attempt, setAttempt] = useState(0);
  const write = useRef<AbortController | null>(null);
  useEffect(() => {
    const read = new AbortController();
    void requestProfile(token, read.signal).then(data => { if (!read.signal.aborted) setResult(data); });
    return () => { read.abort(); write.current?.abort(); };
  }, [token, attempt]);

  async function submit(value: Draft | number) {
    if (write.current) return;
    const controller = new AbortController();
    write.current = controller;
    setBusy(true);
    setNotice(null);
    const data = await requestProfile(token, controller.signal, value);
    if (controller.signal.aborted) return;
    write.current = null;
    setBusy(false);
    setResult(data);
    if (typeof data !== 'string') setNotice(typeof value === 'number' ? 'removed' : 'saved');
  }

  if (result === 'hidden') return null;
  return <section aria-labelledby="recipient-title" aria-busy={busy}
    className="space-y-4 rounded-xl border border-neutral-800 bg-neutral-900/30 p-4 text-sm text-neutral-200 sm:p-6">
    <div><h2 id="recipient-title" className="text-lg font-semibold text-white">{tr('title')}</h2>
      <p className="mt-1">{tr('hint')}</p></div>
    {notice && <p role="status" className="text-emerald-300">{tr(notice)}</p>}
    {result === null ? <p>{tr('loading')}</p> : typeof result === 'string'
      ? <div aria-live="polite">
        <p>{tr(result)}</p>
        <button type="button" className={action + ' text-violet-300'} onClick={() => {
          setResult(null);
          setAttempt(n => n + 1);
        }}>{tr(result === 'error' ? 'retry' : 'reload')}</button>
      </div>
      : <Editor key={result.version} data={result} submit={submit} pending={busy} />}
  </section>;
}

export function OwnerRecipient({ user, token }: { user: ProfileUser | null; token: string | null }) {
  if (!user || !token) return null;
  return <RecipientProfile key={user.id + (user.solana_wallet ?? '')} token={token} />;
}
