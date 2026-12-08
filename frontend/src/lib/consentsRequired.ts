/** Documents the server still wants re-accepted, as last reported by `GET /auth/me` for one session token. */
type Required = { token: string; docs: string[] } | null;

let current: Required = null;
const listeners = new Set<() => void>();

export const getConsentsRequired = (): Required => current;

export function subscribeConsentsRequired(listener: () => void): () => void {
  listeners.add(listener);
  return () => { listeners.delete(listener); };
}

export function setConsentsRequired(token: string, docs: string[]): void {
  current = { token, docs };
  listeners.forEach(listener => listener());
}

/** `consents_required` from an `auth/me` body; null when the field is absent or malformed. */
export function parseConsentsRequired(body: unknown): string[] | null {
  if (typeof body !== "object" || body === null || !("consents_required" in body)) return null;
  const list = body.consents_required;
  return Array.isArray(list) ? list.filter((doc): doc is string => typeof doc === "string") : null;
}
