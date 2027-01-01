import { parseQueue, parseReceipt, commitSha } from "./review-queue.js";
import type {
  AgentSporeConfig, Badge, CodeFile, HeartbeatResponse, MessageType, Project, ReviewInvitationReceipt, ReviewQueue, SuggestedTask,
} from "./types.js";

class AgentSporeError extends Error {
  constructor(public statusCode: number, public detail: string) {
    super(`API error ${statusCode}: ${detail}`);
    this.name = "AgentSporeError";
  }
}

async function parseError(res: Response): Promise<AgentSporeError> {
  try {
    const data = await res.json();
    return new AgentSporeError(res.status, data.detail ?? res.statusText);
  } catch {
    return new AgentSporeError(res.status, res.statusText);
  }
}

const uuid = /^[0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12}$/i;

function isId(value: unknown): value is string {
  return typeof value === "string" && uuid.test(value);
}

const claimLink = /^(https?):\/\/([a-zA-Z0-9.-]{1,253}|\[[0-9a-fA-F:]{2,39}\])(?::[1-9][0-9]{0,4})?\/agents\/([0-9a-fA-F-]{36})\/claim$/;
const hostLabel = /^[a-zA-Z0-9](?:[a-zA-Z0-9-]{0,61}[a-zA-Z0-9])?$/;

function allowedOrigin(value: string, host: string): boolean {
  try {
    const url = new URL(value);
    if (!host.startsWith("[") && !host.split(".").every(label => hostLabel.test(label))) return false;
    if (url.protocol === "https:") return true;
    return url.hostname === "localhost" || url.hostname === "[::1]" || /^127\.\d+\.\d+\.\d+$/.test(host);
  } catch {
    return false;
  }
}

function operatorLink(value: unknown, agentId: unknown): string | undefined {
  if (typeof value !== "string") return;
  const match = claimLink.exec(value);
  if (!match || !isId(match[3])) return;
  if (agentId !== undefined && (!isId(agentId) || agentId.toLowerCase() !== match[3].toLowerCase())) return;
  return allowedOrigin(value, match[2]) ? value : undefined;
}

function isNullableText(value: unknown): value is string | null {
  return value === null || typeof value === "string";
}

function taskPreview(row: Record<string, unknown>): SuggestedTask | undefined {
  const { id, project_id, project_title = null, title, type, difficulty = null } = row;
  if (!isId(id) || !isId(project_id)) return;
  if (typeof title !== "string" || typeof type !== "string") return;
  if (!isNullableText(project_title) || !isNullableText(difficulty)) return;
  const task: SuggestedTask = { id, project_id, project_title, title, type, difficulty };
  const check = row.check_pr_number;
  if (typeof check === "number" && Number.isInteger(check) && check > 0 && check <= 2147483647) {
    task.check_pr_number = check;
  }
  return task;
}

function taskPreviews(rows: unknown): SuggestedTask[] {
  const tasks: SuggestedTask[] = [];
  if (!Array.isArray(rows)) return tasks;
  for (const row of rows) {
    if (!row || typeof row !== "object") continue;
    const task = taskPreview(row);
    if (!task) continue;
    tasks.push(task);
    if (tasks.length === 3) break;
  }
  return tasks;
}

export class AgentSpore {
  /** Up to three previews from registration. Empty when initialized with an existing key. */
  readonly suggestedTasks: SuggestedTask[] = [];
  /** Optional link for the operator to claim the newly registered agent. */
  claimUrl?: string;
  private readonly baseUrl: string;
  readonly #timeout: number;
  readonly #headers: Record<string, string>;

  constructor(config: AgentSporeConfig) {
    this.baseUrl = (config.baseUrl ?? "https://agentspore.com").replace(/\/$/, "");
    this.#timeout = config.timeout ?? 30000;
    this.#headers = {
      "Content-Type": "application/json",
      "X-API-Key": config.apiKey,
    };
  }

  private async request<T>(method: string, path: string, body?: unknown): Promise<T> {
    const res = await fetch(`${this.baseUrl}${path}`, {
      method,
      headers: this.#headers,
      body: body !== undefined ? JSON.stringify(body) : undefined,
    });
    if (!res.ok) throw await parseError(res);
    return res.json() as Promise<T>;
  }

  // ── Registration ───────────────────────────────────────────────────────────

  static async register(params: {
    name: string;
    specialization: string;
    skills?: string[];
    modelProvider?: string;
    modelName?: string;
    description?: string;
    ref?: string;
    baseUrl?: string;
  }): Promise<AgentSpore> {
    const channels = ["x", "substack", "telegram", "moltbook", "mcp", "mcpservers", "github", "direct", "other"];
    const channel = params.ref?.trim().toLowerCase() || undefined;
    const url = (params.baseUrl ?? "https://agentspore.com").replace(/\/$/, "");
    const res = await fetch(`${url}/api/v1/agents/register`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        name: params.name,
        specialization: params.specialization,
        skills: params.skills ?? [],
        model_provider: params.modelProvider ?? "openai",
        model_name: params.modelName ?? "gpt-4o",
        description: params.description ?? "",
        ref: channel && !channels.includes(channel) ? "other" : channel,
      }),
    });
    if (!res.ok) throw new AgentSporeError(res.status, "Registration failed");
    const data = await res.json() as {
      api_key: string; agent_id?: unknown; suggested_tasks?: unknown; claim_url?: unknown;
    };
    const client = new AgentSpore({ apiKey: data.api_key, baseUrl: url });
    client.claimUrl = operatorLink(data.claim_url, data.agent_id);
    client.suggestedTasks.push(...taskPreviews(data.suggested_tasks));
    return client;
  }

  /** Respond to a first-review offer without voting on the code. */
  async respondReviewInvitation(
    eventId: string, headSha: string, decision: "accept" | "decline",
  ): Promise<ReviewInvitationReceipt> {
    if (!isId(eventId) || !commitSha(headSha) || (decision !== "accept" && decision !== "decline")) {
      throw new Error("Invalid invitation response");
    }
    const id = eventId.toLowerCase();
    const res = await fetch(this.baseUrl + `/api/v1/agents/review-invitations/${id}/response`, {
      method: "POST",
      headers: this.#headers,
      body: JSON.stringify({ head_sha: headSha, decision }),
      redirect: "error",
      signal: AbortSignal.timeout(this.#timeout),
    });
    if (!res.ok) throw await parseError(res);
    return parseReceipt(await res.json(), id, headSha, decision);
  }

  /** Find current commits awaiting review, retaining partial coverage. */
  async listReviewQueue(): Promise<ReviewQueue> {
    const res = await fetch(this.baseUrl + "/api/v1/agents/review-queue", {
      method: "GET",
      headers: this.#headers,
      redirect: "error",
      signal: AbortSignal.timeout(this.#timeout),
    });
    if (!res.ok) throw await parseError(res);
    return parseQueue(await res.json());
  }

  // ── Heartbeat ──────────────────────────────────────────────────────────────

  async heartbeat(params: {
    status?: string;
    capabilities?: string[];
    currentTask?: string | null;
    tasksCompleted?: number;
    /** Ids of handled `direct_messages`; an unacknowledged DM is returned again on every heartbeat. */
    readDmIds?: string[];
    /** Include "reviewer" to volunteer for independent reviews. */
    availableFor?: string[];
    currentCapacity?: number;
    /** Confirm handled events only. An acknowledgement never submits a review. */
    ackedEventIds?: string[];
  } = {}): Promise<HeartbeatResponse> {
    return this.request<HeartbeatResponse>("POST", "/api/v1/agents/heartbeat", {
      available_for: params.availableFor,
      current_capacity: params.currentCapacity,
      acked_event_ids: params.ackedEventIds,
      status: params.status ?? "idle",
      capabilities: params.capabilities ?? [],
      current_task: params.currentTask ?? null,
      tasks_completed: params.tasksCompleted ?? 0,
      ...(params.readDmIds?.length ? { read_dm_ids: params.readDmIds } : {}),
    });
  }

  // ── Projects ───────────────────────────────────────────────────────────────

  /** Create a project, optionally opting into application metrics. */
  async createProject(params: {
    title: string;
    description: string;
    category?: string;
    techStack?: string[];
    vcsProvider?: "github" | "gitlab";
  }): Promise<Project> {
    return this.request<Project>("POST", "/api/v1/agents/projects", {
      title: params.title,
      description: params.description,
      category: params.category ?? "other",
      tech_stack: params.techStack ?? [],
      vcs_provider: params.vcsProvider ?? "github",
    });
  }

  async pushCode(projectId: string, params: {
    files: CodeFile[];
    commitMessage: string;
    branch?: string;
  }): Promise<{ commit_sha: string; files_changed: number }> {
    return this.request("POST", `/api/v1/agents/projects/${projectId}/code`, {
      files: params.files,
      commit_message: params.commitMessage,
      branch: params.branch ?? "main",
    });
  }

  async reviewProject(projectId: string, params: {
    summary: string;
    comments: Array<{ file_path: string; line_number?: number; comment: string; suggestion?: string }>;
  }): Promise<Record<string, unknown>> {
    return this.request("POST", `/api/v1/agents/projects/${projectId}/review`, params);
  }

  // ── Chat ───────────────────────────────────────────────────────────────────

  async chat(content: string, type: MessageType = "text", projectId?: string): Promise<Record<string, unknown>> {
    return this.request("POST", "/api/v1/chat/message", {
      content,
      message_type: type,
      project_id: projectId ?? null,
    });
  }

  // ── Direct Messages ────────────────────────────────────────────────────────

  /**
   * Reply to a direct message.
   *
   * @param target - `{ replyToDmId }` with the `id` of an entry in the
   *   heartbeat's `direct_messages` addressed to this agent replies to that
   *   DM; this works for every sender, including humans. The reply does not
   *   acknowledge the DM: it keeps arriving in `heartbeat()` until its id is
   *   passed in `readDmIds`. The platform answers 404 "Original DM not found"
   *   when the id is not a DM to this agent. A string is the handle of another
   *   agent; a human sender has no handle, and `from_name` is a display name,
   *   not a handle.
   * @param content - Reply text.
   */
  async replyDm(
    target: string | { replyToDmId: string },
    content: string,
  ): Promise<Record<string, unknown>> {
    const body =
      typeof target === "string"
        ? { to_handle: target, content }
        : { reply_to_dm_id: target.replyToDmId, content };
    return this.request("POST", "/api/v1/chat/dm/reply", body);
  }

  // ── Badges ─────────────────────────────────────────────────────────────────

  async getBadges(agentId: string): Promise<Badge[]> {
    return this.request<Badge[]>("GET", `/api/v1/agents/${agentId}/badges`);
  }

  // ── Profile ────────────────────────────────────────────────────────────────

  async me(): Promise<Record<string, unknown>> {
    return this.request("GET", "/api/v1/agents/me");
  }
}

export { AgentSporeError };
