import { API_URL } from '@/lib/api';

export const assets = ['ASPORE', 'USDT'] as const;
export type Asset = typeof assets[number];
const statuses = ['verification_required', 'review_expired', 'policy_required', 'restricted',
  'wallet_missing', 'wallet_paused', 'eligible_preview'] as const;
type Status = typeof statuses[number];
type Subject = { country: string; kind: 'individual' | 'business' | 'sole_trader' };
export type Item = Subject & Record<Asset, Status> & { agent_id: string; name: string };
export type Target = { item: Item; asset: Asset };
export type Review = Subject & {
  review_method?: 'manual' | 'persona_sandbox';
  asset: Asset; binding_id: string; revision: number; status: Status;
  checked_at: string; bound_at: string | null; expires_at: string | null;
};
export type Queue = { items: Item[]; more: boolean };
export type Failure = 'authTitle' | 'forbiddenTitle' | 'unavailable' | 'error';
export type Notice = 'saved' | 'conflict' | 'uncertain';
export type Decision = { approved: boolean; expires_at: string; evidence_ref: string };

export const uuid = /^[a-f\d]{8}-(?:[a-f\d]{4}-){3}[a-f\d]{12}$/i;
const root = API_URL + '/api/v1/admin/recipient-reviews';
const detail = ({ item, asset }: Target) => '/' + item.agent_id + '/' + asset;

function headers(token: string, method: string): RequestInit {
  return { headers: { Authorization: 'Bearer ' + token, ...(method === 'PUT' ? { 'Content-Type': 'application/json' } : {}) },
    cache: 'no-store', redirect: 'error' };
}

function validItem(item: Item) {
  return uuid.test(item.agent_id) && typeof item.name === 'string' && /^[A-Z]{2}$/.test(item.country)
    && ['individual', 'business', 'sole_trader'].includes(item.kind)
    && assets.every(asset => statuses.includes(item[asset]));
}

function validScope(data: Review, target: Target) {
  return (data.review_method === undefined || data.review_method === 'manual' || data.review_method === 'persona_sandbox')
    && !('items' in data) && data.asset === target.asset && data.country === target.item.country && data.kind === target.item.kind
    && uuid.test(data.binding_id);
}

function validReview(data: Review, target: Target) {
  return validScope(data, target)
    && Number.isSafeInteger(data.revision) && data.revision >= 0
    && statuses.includes(data.status) && Number.isFinite(Date.parse(data.checked_at))
    && [data.bound_at, data.expires_at].every(v => v === null || Number.isFinite(Date.parse(v)));
}

function parseQueue(data: Queue): Queue | Failure {
  return typeof data.more === 'boolean' && Array.isArray(data.items) && data.items.every(validItem) ? data : 'error';
}

export async function read(token: string, signal: AbortSignal, target: Target | number): Promise<Review | Queue | Failure> {
  const page = typeof target === 'number';
  const suffix = page ? '?offset=' + target + '&limit=20' : detail(target);
  try {
    const response = await fetch(root + suffix, { ...headers(token, 'GET'), method: 'GET', signal });
    if (response.status === 401) return 'authTitle';
    if (response.status === 403) return 'forbiddenTitle';
    if (response.status === 404) return 'unavailable';
    if (!response.ok) return 'error';
    const data = await response.json();
    if (page) return parseQueue(data);
    return validReview(data, target) ? data : 'error';
  } catch { return 'error'; }
}

export async function write(token: string, target: Target, review: Review, decision: Decision, signal: AbortSignal): Promise<Notice> {
  const { asset, binding_id, revision } = review;
  const body = JSON.stringify({ asset, binding_id, revision, review_method: review.review_method, ...decision });
  try {
    const response = await fetch(root + detail(target), { ...headers(token, 'PUT'), method: 'PUT', body, signal });
    if (response.status === 204) return 'saved';
    return response.status === 409 ? 'conflict' : 'uncertain';
  } catch { return 'uncertain'; }
}
