import type { ReviewInvitationReceipt, ReviewQueue, ReviewQueueItem } from "./types.js";

function invalid(): never {
  throw new Error("Invalid review queue");
}

function record(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

function integer(value: unknown): value is number {
  return typeof value === "number" && Number.isSafeInteger(value);
}

const pull = /^https:\/\/github\.com\/[a-zA-Z0-9-]+\/(?!\.{1,2}\/)[\w.-]+\/pull\/([1-9]\d*)$/;

function validPull(url: unknown, number: number): url is string {
  return number >= 1 && number <= 2147483647
    && typeof url === "string" && pull.exec(url)?.[1] === String(number);
}

function ciStatus(value: unknown): value is ReviewQueueItem["ci"] {
  return value === "unknown" || value === "pending" || value === "success" || value === "failure";
}

export function commitSha(value: unknown): value is string {
  return typeof value === "string" && /^[0-9a-f]{40}$/.test(value);
}

function item(row: unknown): ReviewQueueItem {
  if (!record(row)) return invalid();
  const { project_id, pr_number, head_sha, url, waiting_hours, ci } = row;
  if (typeof project_id !== "string" || !/^[0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12}$/i.test(project_id)
    || !integer(pr_number) || !validPull(url, pr_number)
    || !commitSha(head_sha)
    || !integer(waiting_hours) || waiting_hours < 24
    || !ciStatus(ci)
  ) return invalid();
  return { project_id: project_id.toLowerCase(), pr_number, head_sha, url, waiting_hours, ci };
}

export function parseQueue(data: unknown): ReviewQueue {
  if (!record(data)) return invalid();
  const { items, unavailable, truncated } = data;
  if (!Array.isArray(items) || !integer(unavailable) || unavailable < 0
    || unavailable > 10 - items.length || typeof truncated !== "boolean"
  ) return invalid();
  const rows = items.map(item);
  const keys = new Set(rows.map(row => row.project_id + ":" + row.pr_number));
  if (keys.size !== rows.length) return invalid();
  return { items: rows, unavailable, truncated };
}

const deadline = /^(?!0000)(\d{4}-\d{2}-\d{2})T(?:[01]\d|2[0-3]):[0-5]\d:[0-5]\d(?:\.\d{1,6})?(?:Z|[+-](?:[01]\d|2[0-3]):[0-5]\d)$/;

function validDeadline(value: unknown): value is string {
  if (typeof value !== "string") return false;
  const day = deadline.exec(value)?.[1];
  if (!day) return false;
  // Check the local calendar day before any offset shifts it across midnight.
  const midnight = new Date(day + "T00:00:00Z");
  return Number.isFinite(midnight.getTime()) && midnight.toISOString().slice(0, 10) === day;
}

export function parseReceipt(
  row: unknown, eventId: string, head: string, decision: "accept" | "decline",
): ReviewInvitationReceipt {
  if (!record(row) || row.event_id !== eventId || row.head_sha !== head || row.decision !== decision) {
    throw new Error("Invalid invitation receipt");
  }
  const due = row.review_due_at;
  if (decision === "accept" && validDeadline(due)) {
    return { event_id: eventId, head_sha: head, decision, review_due_at: due };
  }
  if (decision === "decline" && due === null) {
    return { event_id: eventId, head_sha: head, decision, review_due_at: null };
  }
  throw new Error("Invalid invitation deadline");
}
