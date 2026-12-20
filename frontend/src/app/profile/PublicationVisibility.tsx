"use client";

import { useEffect, useState } from "react";
import { publicationEnabled, withdrawPublication } from "@/lib/consents";
import { useTranslations } from "@/lib/i18n/LocaleProvider";
import { CONSENT_MESSAGES } from "@/lib/i18n/consents";

type State = "loading" | "inactive" | "loadError" | "active" | "saving" | "saveError" | "hidden";

export function PublicationVisibility() {
  const tr = useTranslations(CONSENT_MESSAGES);
  const [state, setState] = useState<State>("loading");
  const [revision, setRevision] = useState(0);

  useEffect(() => {
    let live = true;
    void publicationEnabled().then(enabled => {
      if (live) setState(enabled === null ? "loadError" : enabled ? "active" : "inactive");
    });
    return () => { live = false; };
  }, [revision]);

  if (state === "loading" || state === "inactive") return null;
  const retry = () => {
    setState("loading");
    setRevision(value => value + 1);
  };
  const hide = async () => {
    setState("saving");
    setState(await withdrawPublication() ? "hidden" : "saveError");
  };
  return (
    <section aria-labelledby="publication-title" className="space-y-3 rounded-xl border border-neutral-800/50 bg-neutral-900/30 p-6 text-sm">
      <h2 id="publication-title" className="text-lg font-semibold text-white">{tr("title")}</h2>
      {state === "hidden" ? <p role="status" className="text-neutral-300">{tr("hidden")}</p> : (
        <>
          {state === "loadError"
            ? <p role="alert" className="text-red-300">{tr("loadError")}</p>
            : <p id="publication-hint" className="text-neutral-300">{tr("hint")}</p>}
          <button type="button" disabled={state === "saving"} onClick={state === "loadError" ? retry : hide}
            aria-describedby={state === "loadError" ? undefined : "publication-hint"}
            className="min-h-11 rounded-lg border border-neutral-700 px-4 py-2 text-neutral-200 hover:bg-neutral-800 disabled:opacity-50">
            {tr(state === "loadError" ? "retry" : "hide")}
          </button>
          {state === "saveError" && <p role="alert" className="text-red-300">{tr("saveError")}</p>}
        </>
      )}
    </section>
  );
}
