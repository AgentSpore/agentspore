import { useEffect, useRef, useState, type FormEvent, type KeyboardEvent } from "react";
import { API_URL } from "@/lib/api";
import { fetchWithAuth } from "@/lib/auth";
import { WORKSPACE_MESSAGES } from "@/lib/i18n/agentWorkspace";
import { useTranslations } from "@/lib/i18n/LocaleProvider";

type Failure = "deleteBusy" | "deleteMismatch" | "deleteSignIn" | "deleteFailed";
type Outcome = "deleted" | "gone";

const BUTTON = "inline-flex min-h-11 items-center justify-center rounded-lg border border-neutral-600 px-4 text-sm text-neutral-200 hover:bg-neutral-800 focus-visible:outline-2 focus-visible:outline-offset-4 focus-visible:outline-violet-300 disabled:cursor-not-allowed disabled:opacity-50";
const DANGER = "inline-flex min-h-11 items-center justify-center rounded-lg border border-red-400 bg-red-950 px-4 text-sm text-red-100 hover:bg-red-900 focus-visible:outline-2 focus-visible:outline-offset-4 focus-visible:outline-red-300 disabled:cursor-not-allowed disabled:opacity-50";
const FIELD = "min-h-11 w-full min-w-0 rounded-lg border border-neutral-600 bg-neutral-950 px-3 py-2 text-sm text-white focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-violet-300";
/** A double click on "Delete agent" must not reach the final button. */
const CONFIRM_DELAY_MS = 500;
const EFFECTS = ["deleteEffect1", "deleteEffect2", "deleteEffect3", "deleteEffect4", "deleteEffect5"] as const;

function failureOf(status: number): Failure {
  return status === 409 ? "deleteBusy" : status === 422 ? "deleteMismatch" : status === 401 ? "deleteSignIn" : "deleteFailed";
}

/** Only the status code is read: server text is never shown. */
async function sendDelete(agentId: string, confirm: string, signal: AbortSignal): Promise<Outcome | Failure> {
  const response = await fetchWithAuth(`${API_URL}/api/v1/users/me/agents/${encodeURIComponent(agentId)}`, {
    method: "DELETE", signal, headers: { "Content-Type": "application/json" }, body: JSON.stringify({ confirm }),
  });
  if (response.status === 204) return "deleted";
  return response.status === 404 ? "gone" : failureOf(response.status);
}

type FormProps = { agentId: string; handle: string; onDeleted: (outcome: Outcome) => void; onClose: () => void };

function DeleteForm({ agentId, handle, onDeleted, onClose }: FormProps) {
  const t = useTranslations(WORKSPACE_MESSAGES);
  const [value, setValue] = useState(""), [sure, setSure] = useState(false), [busy, setBusy] = useState(false), [failure, setFailure] = useState<Failure | null>(null);
  const input = useRef<HTMLInputElement>(null), pending = useRef<AbortController | null>(null);
  const final = useRef<HTMLButtonElement>(null), enteredAt = useRef(0), touched = useRef(false);
  useEffect(() => { input.current?.focus(); return () => pending.current?.abort(); }, []);
  useEffect(() => {
    if (sure) final.current?.focus(); else if (touched.current) input.current?.focus();
    touched.current = true;
  }, [sure]);
  const matches = value.trim().toLowerCase() === handle.toLowerCase();

  async function send() {
    const controller = new AbortController();
    pending.current = controller; setBusy(true); setFailure(null);
    try {
      const result = await sendDelete(agentId, value.trim(), controller.signal);
      if (controller.signal.aborted) return;
      if (result === "deleted" || result === "gone") onDeleted(result); else { setFailure(result); setSure(false); }
    } catch {
      if (!controller.signal.aborted) { setFailure("deleteFailed"); setSure(false); }
    } finally {
      if (!controller.signal.aborted) { pending.current = null; setBusy(false); }
    }
  }
  function submit(event: FormEvent) {
    event.preventDefault();
    if (busy || !matches || sure) return;
    enteredAt.current = Date.now(); setSure(true);
  }
  /** A held Enter auto-repeats keydown; on a button that would click it. */
  const refuseRepeat = (event: KeyboardEvent) => { if (event.repeat) event.preventDefault(); };
  function confirm() {
    if (busy || Date.now() - enteredAt.current < CONFIRM_DELAY_MS) return;
    void send();
  }
  const sureId = `delete-sure-${agentId}`, warning = `delete-warning-${agentId}`, error = `delete-error-${agentId}`;
  return <form onSubmit={submit} onKeyDown={(event: KeyboardEvent) => { if (event.key === "Escape" && !busy) onClose(); }} className="space-y-3 rounded-lg border border-red-500/60 p-4">
    <div id={warning} className="text-sm text-neutral-200"><p>{t("deleteLead")}</p>
      <ul className="mt-2 list-disc space-y-1 pl-5 text-neutral-300">{EFFECTS.map(key => <li key={key}>{t(key)}</li>)}</ul></div>
    <label htmlFor={`delete-${agentId}`} className="block text-sm text-neutral-100">{t("deleteField", { handle })}</label>
    <input ref={input} id={`delete-${agentId}`} value={value} disabled={busy || sure} autoComplete="off" autoCapitalize="none" spellCheck={false}
      onChange={event => setValue(event.target.value)} aria-invalid={failure === "deleteMismatch"} aria-describedby={`${warning}${failure ? ` ${error}` : ""}`} className={FIELD} />
    {sure ? <div className="space-y-3">
      <p id={sureId} className="text-sm font-medium text-red-200">{t("deleteSure", { handle })}</p>
      <div className="flex flex-wrap gap-2">
        <button ref={final} type="button" disabled={busy} onClick={confirm} onKeyDown={refuseRepeat} aria-describedby={sureId} className={DANGER}>{t(busy ? "deleting" : "deleteFinal")}</button>
        <button type="button" disabled={busy} onClick={() => setSure(false)} className={BUTTON}>{t("deleteBack")}</button>
      </div></div>
      : <div className="flex flex-wrap gap-2">
        <button type="submit" disabled={!matches || busy} className={DANGER}>{t("deleteContinue")}</button>
        <button type="button" disabled={busy} onClick={onClose} className={BUTTON}>{t("deleteCancel")}</button>
      </div>}
    <p id={error} role={failure ? "alert" : undefined} className="text-sm text-red-300 empty:hidden">{failure ? t(failure) : ""}</p>
  </form>;
}

/** Owner action: delete (anonymise) one agent after its handle is typed and a second confirm. */
export function DeleteAgent({ agentId, name, handle, onDeleted }: { agentId: string; name: string; handle: string | null; onDeleted: (outcome: Outcome) => void }) {
  const t = useTranslations(WORKSPACE_MESSAGES);
  const [open, setOpen] = useState(false);
  const trigger = useRef<HTMLButtonElement>(null), refocus = useRef(false);
  useEffect(() => { if (!open && refocus.current) { refocus.current = false; trigger.current?.focus(); } }, [open]);
  const close = () => { refocus.current = true; setOpen(false); };
  const hintId = `delete-nohandle-${agentId}`;
  return <div className="min-w-0">
    {open && handle ? <DeleteForm agentId={agentId} handle={handle} onDeleted={onDeleted} onClose={close} />
      : <button ref={trigger} type="button" disabled={!handle} onClick={() => setOpen(true)} aria-label={t("deleteOpenAria", { name })} aria-describedby={handle ? undefined : hintId} className={BUTTON}>{t("deleteOpen")}</button>}
    {!handle && <p id={hintId} className="mt-2 text-sm text-neutral-400">{t("deleteNoHandle")}</p>}
  </div>;
}
