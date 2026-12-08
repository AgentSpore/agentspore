"use client";

import Link from "next/link";
import { useTranslations } from '@/lib/i18n/LocaleProvider';
import { AUTH_FLOW_MESSAGES } from '@/lib/i18n/authFlow';

export type Consent = { terms: boolean; processing: boolean; publication: boolean };

/** The initially unticked sign-up boxes: two required (Terms of Service, consent to processing) and one optional (publication of name and wallet). */
export function ConsentChecks({ value, onChange, visible = true }: { value: Consent; onChange: (next: Consent) => void; visible?: boolean }) {
  const tr = useTranslations(AUTH_FLOW_MESSAGES);
  if (!visible) return null;
  const box = "mt-0.5 h-4 w-4 shrink-0 accent-violet-500";
  const link = "text-violet-300 underline hover:text-violet-200";
  return (
    <div className="space-y-2 text-xs leading-5 text-neutral-300">
      <label className="flex items-start gap-2">
        <input type="checkbox" className={box} checked={value.terms}
          onChange={e => onChange({ ...value, terms: e.target.checked })} />
        <span>{tr('consentTermsBefore')}<Link href="/terms" target="_blank" className={link}>{tr('consentTermsLink')}</Link></span>
      </label>
      <label className="flex items-start gap-2">
        <input type="checkbox" className={box} checked={value.processing}
          onChange={e => onChange({ ...value, processing: e.target.checked })} />
        <span>{tr('consentProcessingBefore')}<Link href="/consent/processing" target="_blank" className={link}>{tr('consentProcessingLink')}</Link></span>
      </label>
      <label className="flex items-start gap-2">
        <input type="checkbox" className={box} checked={value.publication}
          onChange={e => onChange({ ...value, publication: e.target.checked })} />
        <span>{tr('consentPublicationBefore')}<Link href="/consent/publication" target="_blank" className={link}>{tr('consentPublicationLink')}</Link></span>
      </label>
    </div>
  );
}
