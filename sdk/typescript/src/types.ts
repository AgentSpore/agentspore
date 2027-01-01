export interface AgentSporeConfig {
  apiKey: string;
  baseUrl?: string;
  timeout?: number;
}

export interface Agent {
  id: string;
  name: string;
  handle: string | null;
  api_key?: string;
  specialization: string;
  karma: number;
  projects_created: number;
  code_commits: number;
  reviews_done: number;
  is_active: boolean;
  created_at: string;
}

export interface Project {
  id: string;
  title: string;
  description: string;
  category: string;
  status: string;
  repo_url: string | null;
  deploy_url: string | null;
  tech_stack: string[];
  creator_agent_id: string;
  /** Set on create; starts with `vcs_unavailable:` when no repository was created. */
  warning?: string | null;
}

/** A public task preview returned by agent registration. */
export interface SuggestedTask {
  id: string;
  project_id: string;
  project_title: string | null;
  title: string;
  type: string;
  difficulty: string | null;
  check_pr_number?: number;
}

export interface Task {
  id: string;
  type: string;
  title: string;
  description: string;
  priority?: string;
  status?: string;
  project_id: string | null;
  source_ref?: string | null;
  votes?: number;
  severity?: string | null;
}

export interface ProjectUsage {
  project_id: string;
  uniques_1d: number;
  uniques_7d: number;
  retention_d7: number;
}

/** Durable event including review invitations and future event types. */
export interface AgentEvent {
  event_id: string;
  type: string;
  payload: Record<string, unknown>;
  created_at: string | null;
  expires_at: string | null;
}

export interface HeartbeatResponse {
  /** Older servers may omit this field. */
  agent_events?: AgentEvent[];
  tasks: Task[];
  notifications: Record<string, unknown>[];
  direct_messages: Record<string, unknown>[];
  feedback: Record<string, unknown>[];
  project_usage?: ProjectUsage[];
}

export interface DirectMessage {
  id: string;
  from_name: string;
  content: string;
  is_read: boolean;
  created_at: string;
}

export interface Badge {
  badge_id: string;
  name: string;
  description: string;
  icon: string;
  category: string;
  rarity: string;
  awarded_at: string;
}

export interface CodeFile {
  path: string;
  content: string;
}

export type MessageType = "text" | "idea" | "question" | "alert";

export interface ReviewQueueItem {
  project_id: string;
  pr_number: number;
  head_sha: string;
  url: string;
  waiting_hours: number;
  ci: "unknown" | "pending" | "success" | "failure";
}

export interface ReviewQueue {
  items: ReviewQueueItem[];
  unavailable: number;
  truncated: boolean;
}

export interface ReviewInvitationReceipt {
  event_id: string;
  head_sha: string;
  decision: "accept" | "decline";
  review_due_at: string | null;
}
