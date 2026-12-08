import { useEffect, useRef, useState, type FormEvent, type KeyboardEvent } from "react";
import { API_URL } from "@/lib/api";
import { fetchWithAuth } from "@/lib/auth";
import { agentRenameMessages } from "@/lib/i18n/agentRename";
import { useTranslations } from "@/lib/i18n/LocaleProvider";

type Problem = { key: "tooShort" | "taken" | "tooSoonHours" | "tooSoonMinutes" | "tooSoon" | "notFound" | "signIn" | "failed"; n?: number; suggested?: string };

const BUTTON = "inline-flex min-h-11 items-center justify-center rounded-lg border border-neutral-600 px-4 text-sm text-neutral-200 hover:bg-neutral-800 focus-visible:outline-2 focus-visible:outline-offset-4 focus-visible:outline-violet-300 disabled:cursor-not-allowed disabled:opacity-50";
const FIELD = "min-h-11 w-full min-w-0 rounded-lg border border-neutral-600 bg-neutral-950 px-3 py-2 text-sm text-white focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-violet-300";

function field(body: unknown, key: string): unknown {
  if (typeof body !== "object" || body === null || !(key in body)) return undefined;
  return (body as Record<string, unknown>)[key];
}

/** The backend nests details under `detail` ({code, detail: {reason_code, suggested_name, retry_after}}); top-level keys are a fallback. */
function detailField(body: unknown, key: string): unknown {
  return field(field(body, "detail"), key) ?? field(body, key);
}

function retryProblem(header: string | null, body: unknown): Problem {
  const seconds = Number(header ?? detailField(body, "retry_after"));
  if (!Number.isFinite(seconds) || seconds <= 0) return { key: "tooSoon" };
  return seconds >= 3600 ? { key: "tooSoonHours", n: Math.ceil(seconds / 3600) } : { key: "tooSoonMinutes", n: Math.ceil(seconds / 60) };
}

async function problemOf(response: Response): Promise<Problem> {
  const body: unknown = await response.json().catch(() => null);
  if (response.status === 409) {
    const suggested = detailField(body, "suggested_name");
    return { key: "taken", suggested: typeof suggested === "string" && suggested ? suggested : undefined };
  }
  if (response.status === 429) return retryProblem(response.headers.get("Retry-After"), body);
  if (response.status === 422) return { key: "tooShort" };
  if (response.status === 401) return { key: "signIn" };
  return { key: response.status === 404 ? "notFound" : "failed" };
}

function validLength(name: string): boolean {
  const length = [...name].length;
  return length >= 3 && length <= 200;
}

function isFieldProblem(problem: Problem | null): boolean {
  return problem?.key === "tooShort" || problem?.key === "taken";
}

async function sendRename(agentId: string, name: string, signal: AbortSignal): Promise<{ name: string } | Problem> {
  const response = await fetchWithAuth(`${API_URL}/api/v1/users/me/agents/${encodeURIComponent(agentId)}`, {
    method: "PATCH", signal, headers: { "Content-Type": "application/json" }, body: JSON.stringify({ name }),
  });
  if (!response.ok) return problemOf(response);
  const body: unknown = await response.json().catch(() => null);
  const saved = typeof body === "object" && body !== null && "name" in body && typeof body.name === "string" ? body.name : name;
  return { name: saved };
}

type FormProps = { agentId: string; name: string; onSaved: (name: string) => void; onClose: () => void };

function RenameForm({ agentId, name, onSaved, onClose }: FormProps) {
  const t = useTranslations(agentRenameMessages);
  const [value, setValue] = useState(name), [busy, setBusy] = useState(false), [problem, setProblem] = useState<Problem | null>(null);
  const input = useRef<HTMLInputElement>(null), pending = useRef<AbortController | null>(null);
  useEffect(() => { input.current?.focus(); return () => pending.current?.abort(); }, []);

  async function submit(event: FormEvent) {
    event.preventDefault();
    const trimmed = value.trim();
    if (busy) return;
    if (!validLength(trimmed)) { setProblem({ key: "tooShort" }); return; }
    const controller = new AbortController();
    pending.current = controller; setBusy(true); setProblem(null);
    try {
      const result = await sendRename(agentId, trimmed, controller.signal);
      if (controller.signal.aborted) return;
      if ("key" in result) setProblem(result); else onSaved(result.name);
    } catch {
      if (!controller.signal.aborted) setProblem({ key: "failed" });
    } finally {
      if (!controller.signal.aborted) { pending.current = null; setBusy(false); }
    }
  }
  const suggested = problem?.suggested;
  const useSuggested = () => { setValue(suggested ?? ""); setProblem(null); input.current?.focus(); };
  const describedBy = `rename-hint-${agentId}${problem ? ` rename-error-${agentId}` : ""}`;
  return <form onSubmit={event => void submit(event)} onKeyDown={(event: KeyboardEvent) => { if (event.key === "Escape" && !busy) onClose(); }} className="space-y-2">
    <label htmlFor={`rename-${agentId}`} className="block text-sm text-neutral-100">{t("field")}</label>
    <input ref={input} id={`rename-${agentId}`} value={value} disabled={busy} autoComplete="off" onChange={event => setValue(event.target.value)}
      aria-invalid={isFieldProblem(problem)} aria-describedby={describedBy} className={FIELD} />
    <p id={`rename-hint-${agentId}`} className="text-xs text-neutral-400">{t("hint")}</p>
    <div className="flex flex-wrap gap-2">
      <button type="submit" disabled={busy} className={BUTTON}>{t(busy ? "saving" : "save")}</button>
      <button type="button" disabled={busy} onClick={onClose} className={BUTTON}>{t("cancel")}</button>
      {suggested && <button type="button" disabled={busy} onClick={useSuggested} className={BUTTON}>{t("useSuggested", { name: suggested })}</button>}
    </div>
    <p id={`rename-error-${agentId}`} role={problem ? "alert" : undefined} className="text-sm text-red-300 empty:hidden">{problem ? t(problem.key, { n: problem.n ?? 0 }) : ""}</p>
  </form>;
}

/** Owner action: rename one agent in place. The handle is never edited. */
export function RenameAgent({ agentId, name, onRenamed }: { agentId: string; name: string; onRenamed: (name: string) => void }) {
  const t = useTranslations(agentRenameMessages);
  const [open, setOpen] = useState(false), [savedName, setSavedName] = useState<string | null>(null);
  const trigger = useRef<HTMLButtonElement>(null), refocus = useRef(false);
  useEffect(() => { if (!open && refocus.current) { refocus.current = false; trigger.current?.focus(); } }, [open]);
  const close = () => { refocus.current = true; setOpen(false); };
  const saved = (next: string) => { setSavedName(next); onRenamed(next); close(); };
  return <div className="min-w-0">
    {open ? <RenameForm agentId={agentId} name={name} onSaved={saved} onClose={close} />
      : <button ref={trigger} type="button" onClick={() => { setSavedName(null); setOpen(true); }} aria-label={t("renameAria", { name })} className={BUTTON}>{t("rename")}</button>}
    <p role="status" className="mt-2 text-sm text-neutral-300 empty:hidden">{savedName && !open ? t("saved", { name: savedName }) : ""}</p>
  </div>;
}
