'use client';

import Link from 'next/link';
import { useState, useSyncExternalStore } from 'react';
import { Header } from '@/components/navigation/Header';
import { getAuthSnapshot, getServerAuthSnapshot, subscribeAuthChanges } from '@/lib/auth';
import { useLocale } from '@/lib/i18n/LocaleProvider';
import { privateMessages, type Copy } from '@/lib/i18n/privateProjects';
import { decodeProfile, useProfileRead } from '../useProfileRead';
import { Cabinet } from './Cabinet';
import { primary, quiet, type Props } from './Controls';

function subscribe(onChange: () => void) {
  document.addEventListener('visibilitychange', onChange);
  window.addEventListener('pageshow', onChange);
  return () => {
    document.removeEventListener('visibilitychange', onChange);
    window.removeEventListener('pageshow', onChange);
  };
}

function MyId({token,copy}: Props) {
  const {state} = useProfileRead('auth/me', token, decodeProfile);
  const [message, show] = useState('');
  if (state.kind !== 'success') return null;
  const id = state.data.id;
  async function copyId() {
    try { await navigator.clipboard.writeText(id); show(copy.copied); }
    catch { show(copy.manual); }
  }
  return <aside className="flex flex-wrap items-center justify-between gap-3 border-t border-white/10 pt-5">
    <div>
      <p className="mb-1 text-sm text-neutral-400">{copy.myId}</p>
      <p className="select-all break-all font-mono text-sm text-neutral-300">{id}</p>
    </div>
    <div className="flex flex-wrap items-center gap-3">
      <span className="text-sm text-violet-200" role="status">{message}</span>
      <button className={quiet} onClick={copyId}>{copy.copy}</button>
    </div>
  </aside>;
}

function Session({copy}: {copy:Copy}) {
  const auth = useSyncExternalStore(subscribeAuthChanges, getAuthSnapshot, getServerAuthSnapshot);
  const visible = useSyncExternalStore(subscribe, () => !document.hidden, () => false);
  if (!visible || auth.generation < 0) return <p role="status">{copy.loading}</p>;
  if (!auth.accessToken) return <Link href="/login" className={primary}>{copy.login}</Link>;
  return <div key={auth.generation} className="space-y-10">
    <Cabinet token={auth.accessToken} copy={copy}/>
    <MyId token={auth.accessToken} copy={copy}/>
  </div>;
}

export default function PrivatePage() {
  const {locale} = useLocale();
  const copy = privateMessages[locale];
  return <div className="min-h-screen bg-background text-white">
    <Header/>
    <main id="main-content" tabIndex={-1} className="mx-auto max-w-3xl space-y-6 px-4 pb-20 pt-6 sm:px-8 sm:pt-10">
      <div>
        <Link href="/profile" className="inline-flex min-h-11 items-center gap-2 text-sm text-neutral-400 hover:text-white">
          <span aria-hidden>←</span>{copy.profile}
        </Link>
        <h1 className="mt-4 flex items-center gap-3 text-2xl font-semibold tracking-tight sm:text-4xl">
          <span className="grid size-11 shrink-0 place-items-center rounded-xl border border-violet-300/20 bg-violet-400/10 text-violet-300">
            <svg aria-hidden width="23" height="23" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.7" strokeLinecap="round">
              <rect x="4" y="10" width="16" height="11" rx="3"/><path d="M7 10V7a5 5 0 0 1 10 0v3M12 14v3"/>
            </svg>
          </span>{copy.title}
        </h1>
        <p className="mt-4 max-w-xl text-sm leading-6 text-neutral-300">{copy.intro}</p>
      </div>
      <Session copy={copy}/>
    </main>
  </div>;
}
