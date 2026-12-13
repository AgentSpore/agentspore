import { API_URL } from "./api";
import { fetchWithAuth, getAuthSnapshot } from "./auth";

export const REVIEW_LIMIT = 20;
const uuid = /^[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}$/i;

function valid(condition: unknown): asserts condition {
  if (!condition) throw new Error("Invalid sandbox review");
}
function object(value: unknown): asserts value is Record<string, unknown> {
  valid(value && typeof value === "object" && !Array.isArray(value));
}
function natural(value: unknown): asserts value is number {
  valid(typeof value === "number" && Number.isSafeInteger(value) && value >= 0);
}
function identity({ order_id, price_cents }: Record<string, unknown>) {
  valid(typeof order_id === "string" && uuid.test(order_id));
  natural(price_cents);
  valid(price_cents > 0 && price_cents <= 3000);
  return { order_id, price_cents };
}
function assignment(value: unknown) {
  object(value);
  const { opened_at, target_at, overdue, appeal } = value;
  valid(typeof opened_at === "string" && Number.isFinite(Date.parse(opened_at)));
  if (appeal === true) {
    valid(target_at === null && overdue === false);
    return { ...identity(value), opened_at, target_at, overdue, appeal };
  }
  valid(appeal === undefined || appeal === false);
  valid(typeof target_at === "string" && Number.isFinite(Date.parse(target_at)));
  valid(typeof overdue === "boolean");
  return { ...identity(value), opened_at, target_at, overdue, appeal: false };
}

export function decodeReviews(value: unknown) {
  object(value);
  const { items, total, limit, offset } = value;
  natural(total);
  natural(offset);
  valid(limit === REVIEW_LIMIT && Array.isArray(items) && items.length <= REVIEW_LIMIT);
  return { items: items.map(assignment), total, offset };
}

function decodeAppeal(value: unknown, limit: number) {
  if (value == null) return null;
  object(value);
  const { receipt_id, original_cents, original_reason, grounds } = value;
  natural(receipt_id);
  natural(original_cents);
  valid(receipt_id > 0 && original_cents <= limit);
  valid(typeof original_reason === "string" && original_reason.trim());
  valid(typeof grounds === "string" && grounds.trim());
  return { receipt_id, original_cents, original_reason, grounds };
}

export function decodeReview(value: unknown) {
  object(value);
  const { criteria, result_id, evidence_url, evidence_sha256 } = value;
  valid(typeof criteria === "string" && criteria.trim());
  valid(typeof result_id === "string" && uuid.test(result_id));
  valid(typeof evidence_url === "string" && evidence_url.startsWith("https://"));
  valid(typeof evidence_sha256 === "string" && /^[a-f0-9]{64}$/.test(evidence_sha256));
  const order = identity(value);
  const appeal = decodeAppeal(value.appeal, order.price_cents);
  return { ...order, appeal, criteria, result_id, evidence_url, evidence_sha256 };
}

export type ReviewCase = ReturnType<typeof decodeReview>;
export type ReviewPage = ReturnType<typeof decodeReviews>;
export type Assignment = ReviewPage["items"][number];

/** Reject a case if the queue and detail disagree about the order or review type. */
export function matchesAssignment(item: Assignment, review: ReviewCase) {
  return review.order_id === item.order_id && review.price_cents === item.price_cents && Boolean(review.appeal) === item.appeal;
}

export type Outcome = "saved" | "stale" | "auth";

/** Submit an immutable decision or recommendation, preserving the request ID across retries. */
export async function resolveReview(review: ReviewCase, token: string, body: string, signal: AbortSignal): Promise<Outcome | "invalid"> {
  if (getAuthSnapshot().accessToken !== token) return "auth";
  const action = review.appeal ? "reconsider" : "resolve";
  const response = await fetchWithAuth(`${API_URL}/api/v1/users/me/sandbox-reviews/${review.order_id}/${action}`, {
    method: "POST", cache: "no-store", signal: AbortSignal.any([signal, AbortSignal.timeout(15000)]),
    headers: { "Content-Type": "application/json" }, body,
  });
  if (response.status === 422) return "invalid";
  if (response.status === 401) return "auth";
  if (response.status === 403 || response.status === 404 || response.status === 409) return "stale";
  valid(response.ok);
  const receipt: unknown = await response.json();
  object(receipt);
  natural(receipt.receipt_id);
  valid(receipt.receipt_id > 0);
  return "saved";
}
