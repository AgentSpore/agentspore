"use client";

import Link from "next/link";
import { useEffect, useState } from "react";
import { acceptConsents, CONSENT_PATHS, readConsents, withdrawConsent, type ConsentRow } from "@/lib/consents";
import { localeTag } from "@/lib/i18n/locale";
import { useLocale, useTranslations } from "@/lib/i18n/LocaleProvider";
import { CONSENT_MESSAGES } from "@/lib/i18n/consents";

const NAMES = {
  terms: "docTerms", privacy: "docPrivacy", "consent-processing": "docProcessing",
  "consent-publication": "docPublication", "content-rules": "docRules",
} as const;

/** Only the documents a user gives; the privacy policy and content rules are notices, not consents. */
const GIVEN: readonly string[] = ["terms", "consent-processing", "consent-publication"];

type Load = { kind: "loading" } | { kind: "error" } | { kind: "ready"; rows: ConsentRow[] };

function useConsentRows() {
  const [load, setLoad] = useState<Load>({ kind: "loading" });
  const [revision, setRevision] = useState(0);
  useEffect(() => {
    let live = true;
    void readConsents().then(rows => { if (live) setLoad(rows ? { kind: "ready", rows } : { kind: "error" }); });
    return () => { live = false; };
  }, [revision]);
  const reload = () => setRevision(value => value + 1);
  return { load, reload, retry: () => { setLoad({ kind: "loading" }); reload(); } };
}

/** Profile block: what the user accepted, per document, plus the optional publication switch. */
export function ConsentsBlock() {
  const tr = useTranslations(CONSENT_MESSAGES);
  const { locale } = useLocale();
  const { load, reload, retry } = useConsentRows();
  const [busy, setBusy] = useState(false);
  const [failed, setFailed] = useState(false);
  const publication = load.kind === "ready" ? load.rows.find(row => row.doc === "consent-publication") : undefined;
  const flip = async () => {
    if (!publication) return;
    setBusy(true); setFailed(false);
    const done = publication.state === "granted" ? await withdrawConsent("consent-publication") : await acceptConsents(["consent-publication"], locale);
    if (done) reload(); else setFailed(true);
    setBusy(false);
  };
  const describe = (row: ConsentRow) => {
    if (row.state === "withdrawn") return tr("stateWithdrawn");
    if (row.state === "none" || !row.version) return tr("stateNone");
    const date = row.at ? ` · ${new Date(row.at).toLocaleDateString(localeTag(locale))}` : "";
    const base = row.version === row.current_version ? tr("stateGranted", { version: row.version }) : tr("stateGrantedOld", { version: row.version, current: row.current_version });
    return base + date;
  };
  return (
    <section aria-labelledby="consents-title" className="space-y-4 rounded-xl border border-neutral-800/50 bg-neutral-900/30 p-6">
      <h2 id="consents-title" className="text-lg font-semibold text-white">{tr("consentsTitle")}</h2>
      <p className="text-sm text-neutral-400">{tr("consentsIntro")}</p>
      {load.kind === "loading" && <p role="status" className="text-sm text-neutral-400">{tr("consentsLoading")}</p>}
      {load.kind === "error" && (
        <div role="alert" className="space-y-2 text-sm text-red-300">
          <p>{tr("consentsLoadError")}</p>
          <button type="button" onClick={retry} className="min-h-11 rounded-lg border border-neutral-700 px-4 text-neutral-200 hover:bg-neutral-800">{tr("consentsRetry")}</button>
        </div>
      )}
      {load.kind === "ready" && (
        <ul className="divide-y divide-neutral-800/50 text-sm">
          {load.rows.filter(row => GIVEN.includes(row.doc)).map(row => (
            <li key={row.doc} className="flex flex-wrap items-center justify-between gap-x-4 gap-y-1">
              <Link href={CONSENT_PATHS[row.doc]} target="_blank" className="inline-flex min-h-11 items-center text-violet-300 underline hover:text-violet-200">{tr(NAMES[row.doc])}</Link>
              <span className="text-neutral-400">{describe(row)}</span>
            </li>
          ))}
        </ul>
      )}
      {publication && (
        <div className="flex items-start gap-3">
          <button type="button" role="switch" aria-checked={publication.state === "granted"} aria-labelledby="publication-label" aria-describedby="publication-hint"
            disabled={busy} onClick={flip}
            className="flex min-h-11 min-w-11 shrink-0 items-center justify-center disabled:opacity-50">
            <span className={`flex h-6 w-11 items-center rounded-full p-0.5 transition-colors ${publication.state === "granted" ? "bg-violet-500" : "bg-neutral-700"}`}>
              <span className={`h-5 w-5 rounded-full bg-white transition-transform motion-reduce:transition-none ${publication.state === "granted" ? "translate-x-5" : ""}`} />
            </span>
          </button>
          <div className="pt-2.5 text-sm">
            <p id="publication-label" className="font-medium text-white">{tr("publicationSwitch")}</p>
            <p id="publication-hint" className="text-neutral-400">{tr("publicationHint")}</p>
          </div>
        </div>
      )}
      {failed && <p role="alert" className="text-sm text-red-300">{tr("consentsSaveError")}</p>}
    </section>
  );
}
