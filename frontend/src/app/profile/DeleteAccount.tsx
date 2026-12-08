import { useEffect, useRef, useState } from 'react';
import Link from 'next/link';
import { useRouter } from 'next/navigation';
import { API_URL } from '@/lib/api';
import { clearAuthSession, fetchWithAuth, getAuthSnapshot } from '@/lib/auth';
import { useTranslations } from '@/lib/i18n/LocaleProvider';
import { accountDeletionMessages } from '@/lib/i18n/accountDeletion';
import { WELCOME_FOCUS } from '@/components/welcome/focus';

type Failure = 'mismatch' | 'payoutPending' | 'network' | 'unavailable';
const BUTTON = `min-h-11 min-w-11 rounded-lg px-4 py-2 text-sm disabled:opacity-50 ${WELCOME_FOCUS}`;

function sameEmail(typed: string, email: string) { return typed.trim().toLowerCase() === email.trim().toLowerCase(); }

async function reasonCode(response: Response): Promise<unknown> {
  try {
    const body: unknown = await response.json();
    if (typeof body !== 'object' || body === null) return null;
    if ('reason_code' in body) return body.reason_code;
    return 'detail' in body && typeof body.detail === 'object' && body.detail !== null && 'reason_code' in body.detail ? body.detail.reason_code : null;
  } catch { return null; }
}

async function failureOf(response: Response): Promise<Failure> {
  const code = await reasonCode(response);
  if (response.status === 409 && code === 'payout_pending') return 'payoutPending';
  if (response.status === 422 && code === 'confirm_mismatch') return 'mismatch';
  return 'unavailable';
}

/** Anonymises the signed-in account; renders without any request and asks twice before the DELETE. */
export function DeleteAccount({ email }: { email: string }) {
  const tr = useTranslations(accountDeletionMessages);
  const router = useRouter();
  const [typed, setTyped] = useState('');
  const [confirming, setConfirming] = useState(false);
  const [busy, setBusy] = useState(false);
  const [failure, setFailure] = useState<Failure | null>(null);
  const confirmRef = useRef<HTMLButtonElement>(null);
  const startRef = useRef<HTMLButtonElement>(null);
  const restoreFocus = useRef(false);
  useEffect(() => {
    if (confirming) confirmRef.current?.focus();
    else if (restoreFocus.current) { restoreFocus.current = false; startRef.current?.focus(); }
  }, [confirming]);

  function cancel() { restoreFocus.current = true; setConfirming(false); setFailure(null); }

  async function remove() {
    if (busy) return;
    setBusy(true); setFailure(null);
    const { generation } = getAuthSnapshot();
    try {
      const response = await fetchWithAuth(`${API_URL}/api/v1/users/me`, {
        method: 'DELETE', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ confirm: typed.trim().toLowerCase() }),
      });
      if (response.status === 204) { clearAuthSession(generation); router.push('/?account=deleted'); return; }
      if (response.status === 401) { clearAuthSession(generation); setBusy(false); return; }
      setFailure(await failureOf(response));
    } catch { setFailure('network'); }
    setBusy(false);
  }

  return (
    <section aria-labelledby="delete-account-title" className="rounded-xl border border-red-900/40 bg-neutral-900/30 p-5 space-y-3">
      <h2 id="delete-account-title" className="text-sm font-medium text-red-300">{tr('title')}</h2>
      <p className="text-xs text-neutral-400">{tr('warning')}</p>
      <label className="block text-xs text-neutral-300">
        {tr('label')}
        <input type="email" autoComplete="off" value={typed} onChange={event => { setTyped(event.target.value); setConfirming(false); setFailure(null); }}
          className={`mt-1 block min-h-11 w-full rounded-lg border border-neutral-700 bg-neutral-950 px-3 text-sm text-white ${WELCOME_FOCUS}`} />
      </label>
      {confirming ? (
        <div role="group" aria-label={tr('confirmPrompt')} className="space-y-2">
          <p className="text-xs text-red-300">{tr('confirmPrompt')}</p>
          <div className="flex flex-wrap gap-2">
            <button ref={confirmRef} type="button" onClick={remove} disabled={busy} className={`${BUTTON} bg-red-700 text-white hover:bg-red-600`}>
              {busy ? tr('deleting') : tr('confirmButton')}
            </button>
            <button type="button" onClick={cancel} disabled={busy} className={`${BUTTON} border border-neutral-600 text-neutral-100 hover:bg-neutral-800`}>{tr('cancel')}</button>
          </div>
        </div>
      ) : (
        <button ref={startRef} type="button" onClick={() => setConfirming(true)} disabled={!sameEmail(typed, email)}
          className={`${BUTTON} border border-red-700 text-red-300 hover:bg-red-950/40`}>{tr('button')}</button>
      )}
      {failure && (
        <div role="alert" className="text-xs text-red-400">
          <p>{tr(failure)}</p>
          {failure === 'payoutPending' && <Link href="/privacy" className="underline">{tr('privacyLink')}</Link>}
        </div>
      )}
    </section>
  );
}
