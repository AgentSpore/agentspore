'use client';

import { useEffect, useState, useSyncExternalStore } from 'react';
import Link from 'next/link';
import { Header } from '@/components/navigation/Header';
import { getAuthSnapshot, getServerAuthSnapshot, subscribeAuthChanges } from '@/lib/auth';
import { useTranslations } from '@/lib/i18n/LocaleProvider';
import { adminMessages } from '@/lib/i18n/recipientAdmin';
import { recipientMessages } from '@/lib/i18n/recipientProfile';
import { funnelMessages } from '@/lib/i18n/funnel';
import { assets, read, type Failure, type Notice, type Queue, type Target } from './reviews';
import { DecisionForm } from './DecisionForm';

const control = 'inline-flex min-h-11 items-center rounded-lg border border-neutral-600 px-4 text-violet-200 hover:bg-neutral-800 disabled:opacity-40';
type ListProps = { data: Queue; offset: number; move: (target: Target | number) => void };

function Agents({ data, offset, move }: ListProps) {
  const tr = useTranslations(adminMessages);
  const label = useTranslations(recipientMessages);
  return <>
    {data.items.length === 0 && <p>{tr('empty')}</p>}
    <ul className="space-y-3">
      {data.items.map(item => <li key={item.agent_id}
        className="grid items-center gap-3 rounded-xl border border-neutral-700 bg-neutral-900 p-4 sm:grid-cols-[1.4fr_1fr_1fr]">
        <div className="min-w-0">
          <h2 className="font-semibold text-white [overflow-wrap:anywhere]"><bdi>{item.name}</bdi></h2>
          <p className="mt-1 text-neutral-300">{item.country} · {label(item.kind)}</p>
        </div>
        {assets.map(asset => <button key={asset} onClick={() => move({ item, asset })}
          className="rounded-lg border border-neutral-600 px-3 py-2 text-left hover:border-violet-400 hover:bg-neutral-800">
          <span className="sr-only">{item.name} </span>
          <span className="font-semibold text-violet-200">{asset}</span>
          <span className="block text-neutral-200">{label(item[asset])}</span>
        </button>)}
      </li>)}
    </ul>
    <div className="mt-4 flex flex-wrap items-center justify-between gap-2">
      <button className={control} disabled={!offset} onClick={() => move(offset - 20)}>{tr('previous')}</button>
      <span>{offset / 20 + 1}</span>
      <button className={control} disabled={!data.more} onClick={() => move(offset + 20)}>{tr('next')}</button>
    </div>
  </>;
}

function Problem({ code, retry }: { code: Failure; retry: () => void }) {
  const tr = useTranslations(adminMessages);
  const auth = useTranslations(funnelMessages);
  if (code === 'authTitle') return <Link className={control} href="/login">{auth('signIn')}</Link>;
  if (code === 'forbiddenTitle') return <p role="alert">{auth(code)}</p>;
  return <div className="space-y-3">
    <p role="alert">{tr(code)}</p>
    <button className={control} onClick={retry}>{tr('retry')}</button>
  </div>;
}

function Desk({ token }: { token: string }) {
  const tr = useTranslations(adminMessages);
  const [offset, setOffset] = useState(0);
  const [page, setPage] = useState<{ target: Target | number; notice?: Notice }>({ target: 0 });
  const [data, setData] = useState<Awaited<ReturnType<typeof read>> | null>(null);
  useEffect(() => {
    const controller = new AbortController();
    void read(token, controller.signal, page.target).then(value => {
      if (!controller.signal.aborted) setData(value);
    });
    return () => controller.abort();
  }, [page, token]);

  function move(target: Target | number, notice?: Notice) {
    setData(null);
    if (typeof target === 'number') setOffset(target);
    setPage({ target, notice });
  }

  if (!data) return <p role="status">{tr('loading')}</p>;
  if (typeof data === 'string') return <Problem code={data} retry={() => move(offset)} />;
  if ('items' in data) return <>
    {page.notice && <p className="mb-4 rounded-lg bg-violet-400/10 p-4 text-violet-100" role="status">{tr(page.notice)}</p>}
    <Agents data={data} offset={offset} move={move} />
  </>;
  if (typeof page.target === 'number') return null;
  return <DecisionForm token={token} target={page.target} review={data} finish={result => move(offset, result)} />;
}

export default function ReviewsPage() {
  const tr = useTranslations(adminMessages);
  const auth = useSyncExternalStore(subscribeAuthChanges, getAuthSnapshot, getServerAuthSnapshot);
  const session = auth.accessToken
    ? <Desk key={auth.generation} token={auth.accessToken} />
    : <Problem code="authTitle" retry={() => undefined} />;
  return <div className="min-h-screen bg-neutral-950 text-neutral-100">
    <Header />
    <main id="main-content" tabIndex={-1} className="mx-auto max-w-4xl px-4 py-8 text-sm">
      <h1 className="text-2xl font-semibold text-white">{tr('title')}</h1>
      <p className="mb-6 mt-2 text-neutral-300">{tr('intro')}</p>
      {auth.generation < 0 ? <p>{tr('loading')}</p> : session}
    </main>
  </div>;
}
