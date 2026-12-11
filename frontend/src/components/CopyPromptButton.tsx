"use client";

import { useRef, useState, useSyncExternalStore } from "react";
import { useTranslations } from "@/lib/i18n/LocaleProvider";
import { docsMessages } from "@/lib/i18n/docs";

type CopyState = "idle" | "copied" | "failed";

const subscribeToHydration = () => () => {};
const clientHydrated = () => true;
const serverHydrating = () => false;

/** Copies `text`; the outcome is announced to screen readers through a polite live region. */
export function CopyPromptButton({ text }: { text: string }) {
  const tr = useTranslations(docsMessages);
  const hydrated = useSyncExternalStore(subscribeToHydration, clientHydrated, serverHydrating);
  const [state, setState] = useState<CopyState>("idle");
  const preview = useRef<HTMLDetailsElement>(null);

  const copy = async () => {
    try {
      await navigator.clipboard.writeText(text);
      setState("copied");
    } catch {
      if (preview.current) preview.current.open = true;
      setState("failed");
    }
  };

  return (
    <div className="min-w-0">
      <button
        type="button"
        onClick={copy}
        disabled={!hydrated}
        className="min-h-11 max-w-full wrap-anywhere rounded-lg bg-violet-300 px-[min(1rem,16px)] py-2 text-sm font-semibold text-violet-950 transition-colors enabled:hover:bg-violet-200 disabled:cursor-wait disabled:opacity-50 focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-violet-300"
      >
        {tr("copyPrompt")}
      </button>
      <span role="status" aria-label={tr("copyPrompt")} aria-live="polite" className="mt-2 block text-sm text-neutral-300 empty:sr-only">
        {state === "copied" ? tr("promptCopied") : state === "failed" ? tr("promptCopyFailed") : ""}
      </span>
      <details ref={preview} data-agent-prompt className="min-w-0 max-w-full">
        <summary className="min-h-11 w-fit cursor-pointer content-center rounded py-3 text-sm text-violet-300 hover:text-violet-200 focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-violet-300">
          {tr("previewPrompt")}
        </summary>
        <textarea readOnly value={text} rows={8} data-testid="connect-prompt" aria-label={tr("cPromptTitle")}
          className="block w-full resize-y rounded-lg border border-neutral-700 bg-neutral-950 p-3 font-mono text-base leading-6 text-neutral-200 focus-visible:outline-2 focus-visible:outline-violet-300 sm:text-sm" />
      </details>
    </div>
  );
}
