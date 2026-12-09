'use client';

import { useEffect, useState } from 'react';
import { useRouter, useSearchParams } from 'next/navigation';
import { useTranslations } from '@/lib/i18n/LocaleProvider';
import { accountDeletionMessages } from '@/lib/i18n/accountDeletion';
import { WELCOME_FOCUS } from '@/components/welcome/focus';

const MARKER = 'account';

/** One-time notice after account deletion: read from `?account=deleted`, then the marker leaves the URL. */
export function AccountDeletedNotice() {
  const tr = useTranslations(accountDeletionMessages);
  const router = useRouter();
  const params = useSearchParams();
  const [shown, setShown] = useState(() => params.get(MARKER) === 'deleted');
  useEffect(() => {
    if (params.get(MARKER) !== 'deleted') return;
    const rest = new URLSearchParams(params.toString());
    rest.delete(MARKER);
    const query = rest.toString();
    router.replace(query ? `/?${query}` : '/', { scroll: false });
  }, [params, router]);
  if (!shown) return null;
  return (
    <div role="status" className="fixed inset-x-3 top-20 z-50 mx-auto flex max-w-2xl items-center justify-between gap-3 rounded-xl border border-neutral-700 bg-neutral-900 px-5 py-2 text-sm text-neutral-100 shadow-lg shadow-black/50">
      <p>{tr('deletedNotice')}</p>
      <button type="button" onClick={() => setShown(false)}
        className={`min-h-11 min-w-11 rounded-lg px-3 text-neutral-300 hover:bg-neutral-800 ${WELCOME_FOCUS}`}>{tr('dismiss')}</button>
    </div>
  );
}
