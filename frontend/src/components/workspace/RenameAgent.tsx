import { useEffect, useRef, useState, type FormEvent, type KeyboardEvent } from "react";
import { API_URL } from "@/lib/api";
import { fetchWithAuth } from "@/lib/auth";
import { agentRenameMessages } from "@/lib/i18n/agentRename";
import { useTranslations } from "@/lib/i18n/LocaleProvider";

type Problem = { key: "tooShort" | "taken" | "tooSoonHours" | "tooSoonMinutes" | "tooSoon" | "notFound" | "signIn" | "failed"; n?: number; suggested?: string };

const BUTTON = "inline-flex min-h-11 items-center justify-center rounded-lg border border-neutral-600 px-4 text-sm text-neutral-200 hover:bg-neutral-800 focus-visible:outline-2 focus-visible:outline-offset-4 focus-visible:outline-violet-300 disabled:cursor-not-allowed disabled:opacity-50";
const FIELD = "min-h-11 w-full min-w-0 rounded-lg border border-neutral-600 bg-neutral-950 px-3 py-2 text-sm text-white focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-violet-300";

function retryProblem(header: string | null): Problem {
  const seconds = Number(header);
  if (!header || !Number.isFinite(seconds) || seconds <= 0) return { key: "tooSoon" };
  return seconds >= 3600 ? { key: "tooSoonHours", n: Math.ceil(seconds / 3600) } : { key: "tooSoonMinutes", n: Math.ceil(seconds / 60) };
}

async function suggestionOf(response: Response): Promise<string | undefined> {
  const body: unknown = await response.json().catch(() => null);
  const value = typeof body === "object" && body !== null && "suggested_name" in body ? body.suggested_name : undefined;
  return typeof value === "string" && value ? value : undefined;
}

async function problemOf(response: Response): Promise<Problem> {
  if (response.status === 409) return { key: "taken", suggested: await suggestionOf(response) };
  if (response.status === 429) return retryProblem(response.headers.get("Retry-After"));
  if (response.status === 422) return { key: "tooShort" };
  if (response.status === 401) return { key: "signIn" };
  return { key: response.status === 404 ? "notFound" : "failed" };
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

/** Owner action: rename one agent in place. The handle is never edited. */
export function RenameAgent({ agentId, name, onRenamed }: { agentId: string; name: string; onRenamed: (name: string) => void }) {
  const t = useTranslations(agentRenameMessages);
  const [open, setOpen] = useState(false), [value, setValue] = useState(name), [busy, setBusy] = useState(false);
  const [problem, setProblem] = useState<Problem | null>(null), [savedName, setSavedName] = useState<string | null>(null);
  const input = useRef<HTMLInputElement>(null), trigger = useRef<HTMLButtonElement>(null), pending = useRef<AbortController | null>(null);
  const refocusTrigger = useRef(false);
  useEffect(() => () => pending.current?.abort(), []);
  useEffect(() => { if (open) input.current?.focus(); else if (refocusTrigger.current) { refocusTrigger.current = false; trigger.current?.focus(); } }, [open]);

  const close = () => { refocusTrigger.current = true; setOpen(false); setProblem(null); };
  const begin = () => { setValue(name); setProblem(null); setSavedName(null); setOpen(true); };
  async function submit(event: FormEvent) {
    event.preventDefault();
    const trimmed = value.trim();
    if (busy) return;
    if (trimmed.length < 3 || trimmed.length > 200) { setProblem({ key: "tooShort" }); return; }
    const controller = new AbortController();
    pending.current = controller; setBusy(true); setProblem(null);
    try {
      const result = await sendRename(agentId, trimmed, controller.signal);
      if (controller.signal.aborted) return;
      if ("key" in result) { setProblem(result); return; }
      setSavedName(result.name); onRenamed(result.name); close();
    } catch {
      if (!controller.signal.aborted) setProblem({ key: "failed" });
    } finally {
      if (!controller.signal.aborted) { pending.current = null; setBusy(false); }
    }
  }
  const escape = (event: KeyboardEvent) => { if (event.key === "Escape" && !busy) close(); };
  const message = problem ? t(problem.key, { n: problem.n ?? 0 }) : "";

  return <div className="min-w-0">
    {!open && <button ref={trigger} type="button" onClick={begin} aria-label={t("renameAria", { name })} className={BUTTON}>{t("rename")}</button>}
    {open && <form onSubmit={event => void submit(event)} onKeyDown={escape} className="space-y-2">
      <label htmlFor={`rename-${agentId}`} className="block text-sm text-neutral-100">{t("field")}</label>
      <input ref={input} id={`rename-${agentId}`} value={value} disabled={busy} autoComplete="off" onChange={event => setValue(event.target.value)}
        aria-invalid={problem !== null} aria-describedby={`rename-hint-${agentId}${problem ? ` rename-error-${agentId}` : ""}`} className={FIELD} />
      <p id={`rename-hint-${agentId}`} className="text-xs text-neutral-400">{t("hint")}</p>
      <div className="flex flex-wrap gap-2">
        <button type="submit" disabled={busy} className={BUTTON}>{t(busy ? "saving" : "save")}</button>
        <button type="button" disabled={busy} onClick={close} className={BUTTON}>{t("cancel")}</button>
        {problem?.suggested && <button type="button" disabled={busy} onClick={() => { setValue(problem.suggested ?? ""); setProblem(null); input.current?.focus(); }} className={BUTTON}>{t("useSuggested", { name: problem.suggested })}</button>}
      </div>
    </form>}
    <p id={`rename-error-${agentId}`} role={problem ? "alert" : undefined} className="mt-2 text-sm text-red-300 empty:hidden">{open ? message : ""}</p>
    <p role="status" className="mt-2 text-sm text-neutral-300 empty:hidden">{savedName && !open ? t("saved", { name: savedName }) : ""}</p>
  </div>;
}
