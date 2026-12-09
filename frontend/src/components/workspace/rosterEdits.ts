import { useEffect, useRef, useState } from "react";
import type { AgentWorkspace } from "@/lib/agent-workspace";
import { useTranslations } from "@/lib/i18n/LocaleProvider";
import { WORKSPACE_MESSAGES } from "@/lib/i18n/agentWorkspace";

type Agent = AgentWorkspace["agents"][number];
type Read = { kind: "loading" | "auth" | "error" | "missing" } | { kind: "success"; data: AgentWorkspace };

/** Status text that takes focus on every outcome, even a repeat of the same text: `seq` is the render key and the focus trigger. */
function useFocusedNotice() {
  const [notice, setState] = useState({ text: "", seq: 0 });
  const noticeRef = useRef<HTMLParagraphElement>(null);
  useEffect(() => { if (notice.seq) noticeRef.current?.focus(); }, [notice.seq]);
  const setNotice = (text: string) => setState(current => ({ text, seq: current.seq + 1 }));
  return { notice, setNotice, noticeRef };
}

function applyEdits(data: AgentWorkspace | null, removed: string[], names: Record<string, string>): Agent[] {
  return (data?.agents ?? []).filter(agent => !removed.includes(agent.id)).map(agent => ({ ...agent, name: names[agent.id] ?? agent.name }));
}

/** The loaded roster; while a quiet reload runs, the previous one. */
function pickData(workspace: Read, kept: AgentWorkspace | null, quiet: boolean): AgentWorkspace | null {
  if (workspace.kind === "success") return workspace.data;
  return quiet && workspace.kind === "loading" ? kept : null;
}

/**
 * Owner edits applied on top of the loaded roster: renames and removals show at once, and the
 * delete notice outlives a reload. After a "gone" outcome the previous roster stays on screen
 * while the reload runs and the fresh roster decides what remains.
 */
export function useRosterEdits(workspace: Read, refresh: () => void) {
  const t = useTranslations(WORKSPACE_MESSAGES);
  const [names, setNames] = useState<Record<string, string>>({}), [removed, setRemoved] = useState<string[]>([]);
  const [kept, setKept] = useState<AgentWorkspace | null>(null), [quiet, setQuiet] = useState(false);
  const { notice, setNotice, noticeRef } = useFocusedNotice();
  const fresh = workspace.kind === "success" ? workspace.data : null;
  if (fresh && (kept !== fresh || quiet)) { setKept(fresh); setQuiet(false); }
  const data = pickData(workspace, kept, quiet);
  const feedback = !data && workspace.kind !== "success" ? workspace : null;
  const agents = applyEdits(data, removed, names);
  const deleted = (agent: Agent, outcome: "deleted" | "gone") => {
    setNotice(t(outcome === "deleted" ? "deleteDone" : "deleteGone", { name: agent.name }));
    if (outcome === "gone") reloadQuietly(); else setRemoved(current => [...current, agent.id]);
  };
  const reloadQuietly = () => { setQuiet(true); refresh(); };
  const renamed = (id: string, name: string) => setNames(current => ({ ...current, [id]: name }));
  return { loaded: data !== null, feedback, agents, notice, noticeRef, deleted, renamed };
}
