"use client";

import Link from "next/link";
import { usePathname } from "next/navigation";
import { useEffect, useId, useRef, useState, useSyncExternalStore } from "react";
import { createPortal } from "react-dom";
import { acceptConsents, readConsentsRequired } from "@/lib/consents";
import { getAuthSnapshot, getServerAuthSnapshot, subscribeAuthChanges } from "@/lib/auth";
import { useLocale, useTranslations } from "@/lib/i18n/LocaleProvider";
import { AUTH_FLOW_MESSAGES } from "@/lib/i18n/authFlow";
import { CONSENT_MESSAGES } from "@/lib/i18n/consents";

/** Documents the dialog can ask for, with the public page each one links to. */
const ASKED = { terms: "/terms", "consent-processing": "/consent/processing" } as const;
const LEGAL_PAGES = ["/terms", "/privacy", "/consent", "/rules"];
const FOCUSABLE = 'a[href], button:not([disabled]), input:not([disabled])';
const LINK = "text-violet-300 underline hover:text-violet-200";

function isAsked(doc: string): doc is keyof typeof ASKED {
  return Object.hasOwn(ASKED, doc);
}

/** Keeps Tab inside the dialog; Escape is swallowed because the dialog cannot be dismissed. */
function trapKeys(event: React.KeyboardEvent<HTMLElement>) {
  if (event.key === "Escape") { event.preventDefault(); return; }
  if (event.key !== "Tab") return;
  const items = Array.from(event.currentTarget.querySelectorAll<HTMLElement>(FOCUSABLE));
  const first = items[0], last = items.at(-1);
  if (!first || !last) return;
  const active = document.activeElement;
  if (event.shiftKey && (active === first || active === event.currentTarget)) { event.preventDefault(); last.focus(); }
  else if (!event.shiftKey && active === last) { event.preventDefault(); first.focus(); }
}

/** Makes the rest of the page unreachable while the dialog is open; returns the undo. */
function isolate(dialog: HTMLElement): () => void {
  const opener = document.activeElement;
  const covered = Array.from(document.body.children).filter(el => !el.contains(dialog));
  covered.forEach(el => el.setAttribute("inert", ""));
  const swallowPalette = (event: KeyboardEvent) => {
    if ((event.metaKey || event.ctrlKey) && event.key.toLowerCase() === "k") { event.preventDefault(); event.stopPropagation(); }
  };
  window.addEventListener("keydown", swallowPalette, true);
  return () => {
    covered.forEach(el => el.removeAttribute("inert"));
    window.removeEventListener("keydown", swallowPalette, true);
    if (opener instanceof HTMLElement) opener.focus();
  };
}

/** Blocks the interface until the signed-in user accepts every document the server still requires. */
export function ReacceptModal() {
  const auth = useSyncExternalStore(subscribeAuthChanges, getAuthSnapshot, getServerAuthSnapshot);
  const pathname = usePathname() ?? "/";
  const onLegalPage = LEGAL_PAGES.some(page => pathname === page || pathname.startsWith(`${page}/`));
  const [read, setRead] = useState<{ token: string; docs: string[] } | null>(null);
  useEffect(() => {
    const token = auth.accessToken;
    if (!token) return;
    let live = true;
    void readConsentsRequired().then(docs => { if (live && docs) setRead({ token, docs: docs.filter(isAsked) }); });
    return () => { live = false; };
  }, [auth.accessToken]);
  const required = read?.token === auth.accessToken ? read.docs.filter(isAsked) : [];
  if (!auth.accessToken || onLegalPage || required.length === 0) return null;
  return <Dialog docs={required} onDone={() => setRead({ token: auth.accessToken ?? "", docs: [] })} />;
}

function Dialog({ docs, onDone }: { docs: (keyof typeof ASKED)[]; onDone: () => void }) {
  const tr = useTranslations(CONSENT_MESSAGES);
  const flow = useTranslations(AUTH_FLOW_MESSAGES);
  const { locale } = useLocale();
  const titleId = useId(), bodyId = useId();
  const root = useRef<HTMLDivElement>(null);
  const [ticked, setTicked] = useState<string[]>([]);
  const [state, setState] = useState<"idle" | "saving" | "error">("idle");
  useEffect(() => {
    const dialog = root.current;
    if (!dialog) return;
    const undo = isolate(dialog);
    dialog.querySelector<HTMLElement>("input")?.focus();
    return undo;
  }, []);
  const submit = async () => {
    setState("saving");
    if (await acceptConsents(docs, locale)) onDone(); else setState("error");
  };
  const toggle = (doc: string) => setTicked(list => list.includes(doc) ? list.filter(d => d !== doc) : [...list, doc]);
  const text = { terms: [flow("consentTermsBefore"), flow("consentTermsLink")], "consent-processing": [flow("consentProcessingBefore"), flow("consentProcessingLink")] };
  return createPortal(
    <div className="fixed inset-0 z-[100] flex items-center justify-center bg-black/80 p-4">
      <div ref={root} role="dialog" aria-modal="true" aria-labelledby={titleId} aria-describedby={bodyId} onKeyDown={trapKeys}
        className="w-full max-w-md space-y-4 rounded-xl border border-neutral-800 bg-neutral-950 p-6 text-sm text-neutral-200">
        <h2 id={titleId} className="text-lg font-semibold text-white">{tr("reacceptTitle")}</h2>
        <p id={bodyId} className="text-neutral-300">{tr("reacceptBody")}</p>
        {docs.map(doc => (
          <label key={doc} className="flex min-h-11 items-start gap-3 py-1 leading-5">
            <input type="checkbox" className="mt-0.5 h-5 w-5 shrink-0 accent-violet-500" checked={ticked.includes(doc)} onChange={() => toggle(doc)} />
            <span>{text[doc][0]}<Link href={ASKED[doc]} target="_blank" className={LINK}>{text[doc][1]}</Link></span>
          </label>
        ))}
        {state === "error" && <p role="alert" className="text-red-300">{tr("reacceptError")}</p>}
        <button type="button" onClick={submit} disabled={state === "saving" || ticked.length < docs.length}
          className="min-h-11 w-full rounded-lg bg-white px-4 py-2 text-sm font-medium text-black hover:bg-neutral-200 disabled:cursor-not-allowed disabled:opacity-50">
          {state === "saving" ? tr("reacceptSaving") : tr("reacceptAction")}
        </button>
      </div>
    </div>,
    document.body,
  );
}
