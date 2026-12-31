import { API_URL } from '@/lib/api';

export type Project = { id: string; title: string; repo_name: string; role: 'owner' | 'reader' };
export type Invite = { id: string; user_id: string; accepted_at: string | null; expires_at: string };
export type Incoming = { id: string; owner_id: string; expires_at: string };
const actions = ['invited', 'accepted', 'declined', 'revoked', 'cancelled', 'access_revoked', 'opened'] as const;
export type Entry = { id: string; user_id: string; occurred_at: string; action: typeof actions[number] };
type Rows = { catalog: Project; detail: Project; inbox: Incoming; invitations: Invite; audit: Entry };
export type View = { kind: 'catalog'; query: string } | { kind: 'inbox' }
  | { kind: 'detail' | 'invitations' | 'audit'; id: string };
export type Row<V extends View> = Rows[V['kind']];
export type Command = { kind: 'invite' | 'revoke'; project: string; id: string }
  | { kind: 'accept' | 'decline'; id: string };

export const validId = (id: unknown): id is string =>
  typeof id === 'string' && /^[a-f\d]{8}-(?:[a-f\d]{4}-){3}[a-f\d]{12}$/i.test(id);

function checked(id: string) {
  if (!validId(id)) throw Error('invalid');
  return id;
}

function date(value: unknown) {
  return typeof value === 'string' && Number.isFinite(Date.parse(value));
}

type Fields = Record<string, unknown>;
const validators = {
  audit: (r: Fields) => validId(r.user_id) && date(r.occurred_at) && actions.some(a => a === r.action),
  invitations: (r: Fields) => validId(r.user_id) && date(r.expires_at) && (r.accepted_at === null || date(r.accepted_at)),
  inbox: (r: Fields) => validId(r.owner_id) && date(r.expires_at),
};

function valid<V extends View>(view: V, value: unknown): value is Row<V> {
  if (!value || typeof value !== 'object') return false;
  const r = value as Fields;
  if (!validId(r.id)) return false;
  if (view.kind === 'detail' && r.id !== view.id) return false;
  if (view.kind !== 'detail' && view.kind !== 'catalog') return validators[view.kind](r);
  return validProject(r);
}

function validProject(r: Fields) {
  return typeof r.title === 'string' && typeof r.repo_name === 'string'
    && (r.role === 'owner' || r.role === 'reader');
}

async function request(token: string, signal: AbortSignal, path: string, method = 'GET', body?: object) {
  const response = await fetch(API_URL + '/api/v1/private-projects' + path, {
    method, signal, cache: 'no-store', redirect: 'error', referrerPolicy: 'no-referrer',
    headers: { Authorization: 'Bearer ' + token, ...(body && { 'Content-Type': 'application/json' }) },
    body: body && JSON.stringify(body),
  });
  if (!response.ok) throw Error(response.status === 401 ? 'login' : 'unavailable');
  return response;
}

function readPath(view: View) {
  return view.kind === 'catalog' ? '' : view.kind === 'inbox' ? '/inbox'
    : '/' + checked(view.id) + (view.kind === 'detail' ? '' : '/' + view.kind);
}

export async function read<V extends View>(token: string, view: V, offset: number, signal: AbortSignal) {
  const suffix = '?offset=' + offset;
  const path = readPath(view);
  const response = view.kind === 'catalog' && view.query
    ? await request(token, signal, '/search' + suffix, 'POST', { query: view.query })
    : await request(token, signal, path + (view.kind === 'detail' ? '' : suffix));
  const result: unknown = await response.json();
  const rows: unknown = view.kind === 'detail' ? [result] : result;
  if (!Array.isArray(rows) || rows.length > 50 || !rows.every((r): r is Row<V> => valid(view, r))) {
    throw Error('invalid');
  }
  return rows;
}

export async function access(token: string, id: string, signal: AbortSignal) {
  const result = await request(token, signal, '/' + checked(id) + '/access');
  if (result.status !== 204) throw Error('invalid');
}

export async function change(token: string, op: Command, signal: AbortSignal) {
  const id = checked(op.id);
  if (op.kind === 'invite') {
    const response = await request(token, signal, '/' + checked(op.project) + '/invitations',
      'POST', { user_id: id });
    const data: unknown = await response.json();
    if (!valid({ kind: 'invitations', id: op.project } as const, data) || data.user_id !== id.toLowerCase()) {
      throw Error('invalid');
    }
    return;
  }
  const response = op.kind === 'revoke'
    ? await request(token, signal, '/' + checked(op.project) + '/invitations/' + id, 'DELETE')
    : await request(token, signal, '/invitations/' + id + '/' + op.kind, 'POST');
  if (response.status !== 204) throw Error('invalid');
}
