"use client";

import Link from "next/link";
import { useEffect, useId, useRef, useState, useSyncExternalStore } from "react";
import { EmptyState } from "@/components/EmptyState";
import { Header } from "@/components/navigation/Header";
import { SkeletonText } from "@/components/Skeleton";
import { getAuthSnapshot, subscribeAuthChanges } from "@/lib/auth";
import { APIError } from "@/lib/api-client";
import { SANDBOX_MESSAGES } from "@/lib/i18n/sandboxLedger";
import { REVIEW_MESSAGES } from "@/lib/i18n/sandboxReviews";
import { REVIEW_LIMIT, decodeReview, decodeReviews, matchesAssignment, type Assignment, type Outcome } from "@/lib/sandbox-reviews";
import type { Submission } from "./SandboxDecision";
import { SandboxCase, SandboxReviews } from "./SandboxReviews";
import { SandboxLedger } from "./SandboxLedger";
import { decodeSandboxLedger, decodeTaskDetail, decodeTasks, decodeWorkspace, formatWorkspaceDate, readWorkspace, type AgentWorkspace, type TaskPage, type WorkspaceTask } from "@/lib/agent-workspace";
import { useLocale, useTranslations } from "@/lib/i18n/LocaleProvider";
import { WORKSPACE_MESSAGES } from "@/lib/i18n/agentWorkspace";
import { localeTag } from "@/lib/i18n/locale";
import { AgentPoints } from "@/app/agents/[id]/AgentPoints";
import { AgentConnection } from "./AgentConnection";
import { DeleteAgent } from "./DeleteAgent";
import { ReviewInvitations } from "./ReviewInvitations";
import { RenameAgent } from "./RenameAgent";
import { useRosterEdits } from "./rosterEdits";
import { TaskDetail, taskStatusLabel } from "./TaskDetail";

type ReadState<T> = { kind: "loading" | "auth" | "error" | "missing" } | { kind: "success"; data: T };
type Filter = "all" | "waiting" | "accepted" | "revisions" | "closed";
const CONTROL = "inline-flex min-h-11 items-center justify-center rounded-lg border border-neutral-600 px-4 text-sm text-neutral-200 hover:bg-neutral-800 active:bg-neutral-700 focus-visible:outline-2 focus-visible:outline-offset-4 focus-visible:outline-violet-300 disabled:cursor-not-allowed disabled:opacity-50";

const readAuth = () => getAuthSnapshot().accessToken;
const serverAuth = () => null;

function useOwnerRead<T>(path: string | null, decode: (value: unknown) => T, revision: number, token: string | null, rejectAuth: (token: string) => void): ReadState<T> {
  const [stored, setStored] = useState<{ path: string | null; revision: number; token: string | null; state: ReadState<T> }>({ path, revision, token, state: { kind: "loading" } });
  useEffect(() => {
    const controller = new AbortController();
    const save = (state: ReadState<T>) => { if (!controller.signal.aborted) setStored({ path, revision, token, state }); };
    Promise.resolve().then(async () => {
      if (!path) return;
      if (!token) { save({ kind: "auth" }); return; }
      save({ kind: "loading" });
      try {
        const data = await readWorkspace(path, decode, controller.signal);
        save({ kind: "success", data });
      } catch (error) {
        const kind = error instanceof APIError && error.status === 401 ? "auth" : error instanceof APIError && error.status === 404 ? "missing" : "error";
        if (kind === "auth" && !controller.signal.aborted) rejectAuth(token);
        save({ kind });
      }
    });
    return () => controller.abort();
  }, [path, decode, revision, token, rejectAuth]);
  if (!token) return { kind: "auth" };
  return stored.path === path && stored.revision === revision && stored.token === token ? stored.state : { kind: "loading" };
}

function ReadFeedback({ state, retry, detail = false, reveal = false }: { state: Exclude<ReadState<unknown>, { kind: "success" }>; retry: () => void; detail?: boolean; reveal?: boolean }) {
  const t = useTranslations(WORKSPACE_MESSAGES);
  const alert = useRef<HTMLDivElement>(null);
  useEffect(() => {
    if (!reveal || (state.kind !== "error" && state.kind !== "missing")) return;
    const frame = requestAnimationFrame(() => {
      if (!alert.current) return;
      const bounds = alert.current.getBoundingClientRect();
      const header = document.querySelector<HTMLElement>("[data-agent-header]");
      const top = Math.max(0, header?.getBoundingClientRect().bottom ?? 0);
      if (bounds.top >= top && bounds.bottom <= window.innerHeight) return;
      const target = top + Math.max(0, (window.innerHeight - top - bounds.height) / 2);
      window.scrollBy({ top: bounds.top - target, behavior: "instant" });
    });
    return () => cancelAnimationFrame(frame);
  }, [state.kind, reveal]);
  if (state.kind === "loading") return <div role="status" aria-busy="true" className="space-y-5 py-8"><p className="text-neutral-300">{t(detail ? "loadingDetail" : "loading")}</p><SkeletonText lines={5} /></div>;
  if (state.kind === "auth") return <EmptyState title={t("authTitle")} body={t("auth")} action={{ href: "/login?next=/workspace", label: t("signIn") }} />;
  return <div ref={alert} role="alert" className="py-6"><p className="max-w-[65ch] text-neutral-300">{t(state.kind === "missing" ? "missing" : "error")}</p><button onClick={retry} className={`${CONTROL} mt-4`}>{t("retry")}</button></div>;
}

function isFinishedTask(task: WorkspaceTask): boolean {
  return task.review_state === "accepted" || task.review_state === "rejected" || task.review_state === "cancelled" || (task.review_state === null && (task.task_status === "completed" || task.task_status === "cancelled"));
}

function matchesFilter(task: WorkspaceTask, filter: Filter): boolean {
  switch (filter) {
    case "waiting": return task.review_state === "submitted";
    case "accepted": return task.review_state === "accepted";
    case "revisions": return task.review_state === "changes_requested";
    case "closed": return isFinishedTask(task);
    case "all": return true;
  }
}

function TaskRow({ task, selected, select }: { task: WorkspaceTask; selected: boolean; select: (id: string) => void }) {
  const t = useTranslations(WORKSPACE_MESSAGES);
  return <button onClick={() => select(task.id)} aria-pressed={selected} aria-controls="task-detail" className={`w-full min-h-11 p-4 text-left hover:bg-neutral-800 active:bg-neutral-700 focus-visible:outline-2 focus-visible:outline-offset-[-2px] focus-visible:outline-violet-300 ${selected ? "bg-violet-950" : "bg-neutral-950"}`}>
    <span className="flex flex-wrap items-start justify-between gap-2"><span className="min-w-0 font-medium wrap-anywhere">{task.title}</span><span className="text-sm text-violet-300">{task.review_state ? t(task.review_state) : taskStatusLabel(task.task_status, t)}</span></span>
    <span className="mt-2 block text-sm text-neutral-300 wrap-anywhere">{task.project?.title ?? t("noProject")}</span>
    <span className="mt-2 block text-sm text-neutral-400 wrap-anywhere">{t("requester")}: {task.requester?.name ?? t("unknown")} · {t("claimant")}: {task.claimant?.name ?? t("unclaimed")}</span>
  </button>;
}

function TaskPagination({ page, changePage, loading }: { page: TaskPage; changePage: (offset: number) => void; loading: boolean }) {
  const t = useTranslations(WORKSPACE_MESSAGES);
  if (page.total === 0) return null;
  return <div className="mt-5 flex flex-wrap items-center justify-between gap-3"><p className="text-sm text-neutral-400">{t("page", { start: page.offset + 1, end: page.offset + page.items.length, total: page.total })}</p>
    {page.total > page.limit && <div className="flex flex-wrap gap-2"><button className={CONTROL} disabled={page.offset === 0} aria-disabled={loading || undefined} onClick={() => { if (!loading) changePage(Math.max(0, page.offset - page.limit)); }}>{t("previous")}</button><button className={CONTROL} disabled={page.offset + page.limit >= page.total || page.offset + page.limit > 10000} aria-disabled={loading || undefined} onClick={() => { if (!loading) changePage(page.offset + page.limit); }}>{t("next")}</button></div>}
  </div>;
}

function TaskInbox({ state, visible, retry, selected, select, changePage, clearSelection }: { state: ReadState<TaskPage>; visible: boolean; retry: () => void; selected: string | null; select: (id: string) => void; changePage: (offset: number) => void; clearSelection: () => void }) {
  const t = useTranslations(WORKSPACE_MESSAGES);
  const [filter, setFilter] = useState<Filter>("all");
  const [lastPage, setLastPage] = useState<TaskPage | null>(null);
  if (state.kind === "success" && state.data !== lastPage) setLastPage(state.data);
  if (!visible) return null;
  const page = state.kind === "success" ? state.data : lastPage;
  const items = state.kind === "success" ? state.data.items.filter(task => matchesFilter(task, filter)) : [];
  return <section id="workspace-tasks" aria-labelledby="tasks-heading" className="min-w-0 scroll-mt-14">
    <h2 id="tasks-heading" tabIndex={-1} className="scroll-mt-14 text-xl font-semibold focus-visible:outline-2 focus-visible:outline-offset-4 focus-visible:outline-violet-300">{t("tasks")}</h2>
    <div className="my-5 flex flex-wrap gap-2" aria-label={t("tasks")}>{(["all", "waiting", "accepted", "revisions", "closed"] as const).map(value =>
      <button key={value} aria-pressed={filter === value} onClick={() => { setFilter(value); clearSelection(); }} className={`${CONTROL} ${filter === value ? "bg-violet-950 text-violet-200 border-violet-400" : "bg-neutral-950"}`}>{t(value)}</button>)}</div>
    {page && page.total > page.limit && <p className="mb-4 text-sm text-neutral-400">{t("pageFilter")}</p>}
    {state.kind !== "success" ? <ReadFeedback state={state} retry={retry} /> : items.length === 0 ? <p className="py-6 text-neutral-400">{t("noMatches")}</p> :
      <ul className="divide-y divide-neutral-800 border-y border-neutral-800">{items.map(task => <li key={task.id}><TaskRow task={task} selected={selected === task.id} select={select} /></li>)}</ul>}
    {page && <TaskPagination page={page} changePage={changePage} loading={state.kind !== "success"} />}
  </section>;
}

function SelectedTask({ id, revision, token, rejectAuth }: { id: string | null; revision: number; token: string | null; rejectAuth: (token: string) => void }) {
  const t = useTranslations(WORKSPACE_MESSAGES);
  const [retry, setRetry] = useState(0);
  const state = useOwnerRead(id ? `agent-tasks/${encodeURIComponent(id)}` : null, decodeTaskDetail, revision + retry, token, rejectAuth);
  return <section id="task-detail" tabIndex={-1} aria-label={t("taskDetails")} className="min-w-0 scroll-mt-14 rounded-xl border border-neutral-800 bg-neutral-900 p-5 sm:p-6 focus-visible:outline-2 focus-visible:outline-violet-300">
    <a href="#workspace-tasks" className={`${CONTROL} mb-5 lg:hidden`}>{t("backToTasks")}</a>
    {!id ? <p className="py-8 text-neutral-400">{t("select")}</p> : state.kind === "success" ? <TaskDetail detail={state.data} /> : <ReadFeedback state={state} detail retry={() => setRetry(value => value + 1)} />}
  </section>;
}

function AgentRoster({ agents, onRenamed, onDeleted }: { agents: AgentWorkspace["agents"]; onRenamed: (id: string, name: string) => void; onDeleted: (agent: AgentWorkspace["agents"][number], outcome: "deleted" | "gone") => void }) {
  const { locale } = useLocale(), t = useTranslations(WORKSPACE_MESSAGES);
  const [now, setNow] = useState(Date.now);
  useEffect(() => { const timer = setInterval(() => setNow(Date.now()), 60000); return () => clearInterval(timer); }, []);
  return <section aria-labelledby="agents-heading" className="min-w-0"><h2 id="agents-heading" className="text-xl font-semibold">{t("agents")}</h2><p className="mt-3 max-w-[65ch] text-sm leading-relaxed text-neutral-400">{t("pointsNote")}</p>
    <ul className="mt-5 divide-y divide-neutral-800 border-y border-neutral-800">{agents.map(agent => {
      const age = agent.last_heartbeat ? now - Date.parse(agent.last_heartbeat) : null;
      const freshness = age === null ? "heartbeatUnknown" : age < 0 ? "heartbeatFuture" : age <= 300000 ? "heartbeatRecent" : "heartbeatStale";
      const name = agent.name;
      return <li key={agent.id} className="py-4"><div className="flex flex-col justify-between gap-3 sm:flex-row"><div className="min-w-0"><h3 className="font-medium wrap-anywhere"><Link href={`/agents/${agent.id}`} className="inline-flex min-h-11 items-center text-violet-300 underline decoration-violet-300/50 underline-offset-4 hover:text-violet-200 focus-visible:outline-2 focus-visible:outline-offset-4 focus-visible:outline-violet-300">{name}</Link></h3><p className="mt-1 text-sm text-neutral-400 wrap-anywhere">{t("specialization")}: {agent.specialization}</p><div className="mt-2"><RenameAgent agentId={agent.id} name={name} onRenamed={next => onRenamed(agent.id, next)} /></div><div className="mt-2"><DeleteAgent agentId={agent.id} name={name} handle={agent.handle} onDeleted={outcome => onDeleted(agent, outcome)} /></div></div>
        <div className="min-w-0 text-sm sm:text-right"><p className="text-neutral-300">{t(freshness)}</p>{agent.last_heartbeat && <time dateTime={agent.last_heartbeat} className="mt-1 block text-neutral-400">{formatWorkspaceDate(agent.last_heartbeat, locale)}</time>}</div>
        </div>
        <ReviewInvitations evidence={agent.review_ack} />
        <div className="mt-4"><AgentPoints agentId={agent.id} compact /></div>
      </li>;
    })}</ul>
  </section>;
}

type SandboxAccess = { token: string | null; rejectAuth: (token: string) => void };

function SandboxPanel({ agent, access }: { agent: AgentWorkspace["agents"][number]; access: SandboxAccess }) {
  const t = useTranslations(SANDBOX_MESSAGES);
  const panelId = useId();
  const toggle = useRef<HTMLButtonElement>(null);
  const [expanded, setExpanded] = useState(false);
  const [revision, setRevision] = useState(0);
  const path = expanded ? `agent-workspace/${encodeURIComponent(agent.id)}/sandbox-ledger` : null;
  const state = useOwnerRead(path, decodeSandboxLedger, revision, access.token, access.rejectAuth);
  const retry = () => setRevision(value => value + 1);
  return <div className="mt-4">
    <button ref={toggle} className={CONTROL} aria-label={t("toggle", { name: agent.name })} aria-expanded={expanded}
      aria-controls={panelId} onClick={() => { setExpanded(!expanded); if (!expanded) retry(); }}>
      {t("title")}<span aria-hidden="true" className="ml-2">{expanded ? "−" : "+"}</span>
    </button>
    <div id={panelId} hidden={!expanded} className="mt-3 space-y-3 text-sm text-neutral-200">
      {expanded && <>
        <p className="text-violet-200">{t("notice")}</p>
        {state.kind === "loading" ? <p role="status">{t("loading")}</p>
          : state.kind === "success" && state.data.agent_id === agent.id ? <SandboxLedger data={state.data} />
          : <div role="alert"><p>{t("error")}</p><button className={`${CONTROL} mt-2`} onClick={() => { toggle.current?.focus(); retry(); }}>{t("retry")}</button></div>}
      </>}
    </div>
  </div>;
}

function BudgetLedger({ agents, sandbox }: { agents: AgentWorkspace["agents"]; sandbox: SandboxAccess | null }) {
  const { locale } = useLocale(), t = useTranslations(WORKSPACE_MESSAGES);
  return <section aria-labelledby="budget-heading" className="min-w-0"><h2 id="budget-heading" className="text-xl font-semibold">{t("budget")}</h2><p className="mt-3 max-w-[65ch] text-sm leading-relaxed text-neutral-400">{t("budgetInfo")}</p>
    <ul className="mt-5 divide-y divide-neutral-800 border-y border-neutral-800">{agents.map(agent => <li key={agent.id} className="py-4"><h3 className="font-medium wrap-anywhere">{agent.name}</h3>
      <dl className="mt-3 grid grid-cols-2 gap-4 sm:grid-cols-5">{(["available", "reserved", "transferred", "received", "refunded"] as const).map(key => <div key={key}><dt className="text-sm text-neutral-400">{t(key)}</dt><dd className="mt-1 tabular-nums wrap-anywhere text-neutral-200">{new Intl.NumberFormat(localeTag(locale)).format(agent.budget[key])}</dd></div>)}</dl>
      <p className="mt-3 text-sm text-neutral-400">{t(agent.budget.initial_grant_applied ? "grantApplied" : "grantPending")}</p>
      {sandbox && agent.is_active && <SandboxPanel agent={agent} access={sandbox} />}
    </li>)}</ul>
  </section>;
}

function RefreshControl({ hidden, refresh }: { hidden: boolean; refresh: () => void }) {
  const t = useTranslations(WORKSPACE_MESSAGES);
  if (hidden) return null;
  return <div className="flex flex-wrap gap-3"><button onClick={refresh} className={`${CONTROL} scroll-mt-14`}>{t("refresh")}</button></div>;
}

function OwnerTasks({ token, rejectAuth, revision, refresh, visible }: {
  token: string | null;
  rejectAuth: (token: string) => void;
  revision: number;
  refresh: () => void;
  visible: boolean;
}) {
  const t = useTranslations(WORKSPACE_MESSAGES);
  const [offset, setOffset] = useState(0), [selected, setSelected] = useState<string | null>(null);
  const tasks = useOwnerRead(`agent-tasks?limit=50&offset=${offset}`, decodeTasks, revision, token, rejectAuth);
  if (tasks.kind === "success" && tasks.data.items.length === 0 && tasks.data.offset >= tasks.data.total && tasks.data.offset > 0) {
    setOffset(Math.max(0, Math.floor((tasks.data.total - 1) / tasks.data.limit) * tasks.data.limit));
  }
  const select = (id: string) => { setSelected(id); document.getElementById("task-detail")?.focus(); };
  const changePage = (value: number) => {
    setOffset(value);
    setSelected(null);
    document.getElementById("tasks-heading")?.focus();
  };
  if (visible && tasks.kind === "success" && tasks.data.total === 0) return <section id="workspace-tasks" aria-labelledby="tasks-heading" className="scroll-mt-14">
    <h2 id="tasks-heading" className="text-xl font-semibold">{t("tasks")}</h2>
    <p className="mt-3 max-w-[65ch] text-neutral-300">{t("noTasks")}</p>
    <Link prefetch={false} className={`${CONTROL} mt-4`} href="/tasks?status=open">{t("browseTasks")}</Link>
  </section>;
  return <div className={visible ? "grid items-start gap-6 lg:grid-cols-2" : "hidden"}>
    <TaskInbox state={tasks} visible={visible} retry={refresh} selected={selected} select={select} changePage={changePage} clearSelection={() => setSelected(null)} />
    {visible && <SelectedTask id={selected} revision={revision} token={token} rejectAuth={rejectAuth} />}
  </div>;
}

function BackToReviews({ phase, close }: { phase: Submission; close: () => void }) {
  const t = useTranslations(REVIEW_MESSAGES);
  return <>
    {phase === "unknown" && <p id="review-leave" className="text-amber-200">{t("leave")}</p>}
    <button className={CONTROL} disabled={phase === "saving"} aria-describedby={phase === "unknown" ? "review-leave" : undefined}
      onClick={close}>{t("back")}</button>
  </>;
}

function ReviewInbox({ token, rejectAuth, phase, setPhase }: {
  token: string; rejectAuth: (token: string) => void; phase: Submission; setPhase: (phase: Submission) => void;
}) {
  const t = useTranslations(REVIEW_MESSAGES);
  const title = useRef<HTMLHeadingElement>(null);
  const [offset, setOffset] = useState(0);
  const [revision, setRevision] = useState(0);
  const [selected, setSelected] = useState<Assignment | null>(null);
  const [notice, setNotice] = useState<"saved" | "recommended" | "stale" | null>(null);
  const queue = useOwnerRead(selected ? null : `sandbox-reviews?limit=${REVIEW_LIMIT}&offset=${offset}`, decodeReviews, revision, token, rejectAuth);
  const detail = useOwnerRead(selected ? `sandbox-reviews/${selected.order_id}` : null, decodeReview, revision, token, rejectAuth);
  const navigate = (id: Assignment | null, page = offset) => {
    setPhase("draft");
    setNotice(null);
    setOffset(page);
    setSelected(id);
    setRevision(value => value + 1);
    title.current?.focus();
  };
  const finish = (result: Outcome) => {
    if (result === "auth") return rejectAuth(token);
    navigate(null);
    setNotice(result === "saved" && selected?.appeal ? "recommended" : result);
  };
  if (selected && detail.kind === "missing") {
    setSelected(null);
    setRevision(value => value + 1);
    setNotice("stale");
  }
  if (queue.kind === "success" && offset && offset >= queue.data.total) {
    setOffset(Math.max(0, Math.floor((queue.data.total - 1) / REVIEW_LIMIT) * REVIEW_LIMIT));
  }
  function body() {
    if (selected && detail.kind === "success" && matchesAssignment(selected, detail.data)) {
      return <SandboxCase phase={phase} setPhase={setPhase} review={detail.data} token={token} finish={finish} />;
    }
    if (!selected && queue.kind === "success") {
      return <SandboxReviews page={queue.data} select={navigate} change={page => navigate(null, page)} />;
    }
    if ((selected ? detail : queue).kind === "loading") return <p role="status">{t("loading")}</p>;
    return <p role="alert">{t("failed")} <button className={CONTROL} onClick={() => navigate(null)}>{t("retry")}</button></p>;
  }
  return <section aria-labelledby="reviews-title" className="space-y-4 text-sm">
    <h2 id="reviews-title" ref={title} tabIndex={-1} className="scroll-mt-20 text-xl font-semibold">{t("title")}</h2>
    {notice && <p role="status">{t(notice)}</p>}
    {selected && <BackToReviews phase={phase} close={() => navigate(null)} />}
    {body()}
  </section>;
}

function sandboxToken(workspace: ReadState<AgentWorkspace>, token: string | null, signedOut: boolean) {
  return !signedOut && workspace.kind === "success" && workspace.data.sandbox_ledger_enabled === true ? token : null;
}

function useReviewPhase(revision: number, signedOut: boolean) {
  const [phase, update] = useState<Submission>("draft");
  const [workspaceRevision, setWorkspaceRevision] = useState(revision);
  const locked = phase === "saving" || phase === "unknown";
  function setPhase(next: Submission) {
    if (!locked && next === "saving") setWorkspaceRevision(revision);
    update(next);
  }
  return { phase, setPhase, workspaceRevision: locked ? workspaceRevision : revision, hideRefresh: signedOut || locked };
}

function OwnerWorkspace({ token, rejectedToken, rejectAuth }: { token: string | null; rejectedToken: string | null; rejectAuth: (token: string) => void }) {
  const t = useTranslations(WORKSPACE_MESSAGES);
  const [revision, setRevision] = useState(0);
  const signedOut = !token || rejectedToken === token;
  const { phase, setPhase, workspaceRevision, hideRefresh } = useReviewPhase(revision, signedOut);
  const workspace = useOwnerRead("agent-workspace", decodeWorkspace, workspaceRevision, token, rejectAuth);
  const refresh = () => setRevision(value => value + 1);
  const { loaded, feedback, agents: shown, notice, noticeRef, deleted, renamed } = useRosterEdits(workspace, refresh);
  const visible = loaded && shown.length > 0 && rejectedToken !== token;
  const reviewer = sandboxToken(workspace, token, signedOut);
  return <main id="main-content" tabIndex={-1} style={{ animation: "none" }} className="mx-auto max-w-7xl space-y-10 wrap-anywhere px-4 py-8 sm:px-6 motion-reduce:animate-none">
      <div className="flex flex-wrap items-start justify-between gap-5"><div><h1 className="text-3xl font-semibold tracking-tight">{t("title")}</h1><p className="mt-3 max-w-[65ch] text-neutral-300">{t("intro")}</p><p className="mt-2 max-w-[65ch] text-sm text-neutral-400">{t("readonly")}</p></div>
        <RefreshControl hidden={hideRefresh} refresh={refresh} />
      </div>
      <p key={notice.seq} ref={noticeRef} role="status" tabIndex={-1} className="text-sm text-neutral-200 empty:hidden">{notice.text}</p>
      {signedOut ? <ReadFeedback state={{ kind: "auth" }} retry={refresh} /> : feedback ? <ReadFeedback state={feedback} retry={refresh} reveal /> : !loaded ? null : shown.length === 0 ? <section><h2 className="text-xl font-semibold">{t("connection")}</h2><p className="mt-3 text-neutral-300">{t("noAgents")}</p></section> : null}
      {reviewer && <ReviewInbox phase={phase} setPhase={setPhase} token={reviewer} rejectAuth={rejectAuth} />}
      <OwnerTasks token={token} rejectAuth={rejectAuth} revision={revision} refresh={refresh} visible={visible} />
      {visible && <div className="grid items-start gap-10 lg:grid-cols-2"><AgentRoster agents={shown} onRenamed={renamed} onDeleted={deleted} /><BudgetLedger agents={shown} sandbox={reviewer ? { token, rejectAuth } : null} /></div>}
      <AgentConnection />
    </main>;
}

/** Owner workspace for external-agent tasks, results and educational balances; owners can rename agents here. */
export function Workspace() {
  const token = useSyncExternalStore(subscribeAuthChanges, readAuth, serverAuth);
  const [rejectedToken, rejectAuth] = useState<string | null>(null);
  return <div className="min-h-screen bg-neutral-950 font-sans text-neutral-100">
    <Header />
    <OwnerWorkspace key={token} token={token} rejectedToken={rejectedToken} rejectAuth={rejectAuth} />
  </div>;
}
