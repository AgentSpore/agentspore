import { API_URL } from "./api";
import { fetchWithAuth } from "./auth";
import type { Locale } from "./i18n/locale";

export const CONSENT_DOCS = ["terms", "privacy", "consent-processing", "consent-publication", "content-rules"] as const;
export type ConsentDoc = (typeof CONSENT_DOCS)[number];
export type ConsentState = "granted" | "withdrawn" | "none";

export interface ConsentRow {
  doc: ConsentDoc;
  version: string | null;
  current_version: string;
  state: ConsentState;
  at: string | null;
}

/** Public page of each document; the consent texts live under /consent. */
export const CONSENT_PATHS: Record<ConsentDoc, string> = {
  terms: "/terms", privacy: "/privacy", "consent-processing": "/consent/processing",
  "consent-publication": "/consent/publication", "content-rules": "/rules",
};

const isDoc = (value: unknown): value is ConsentDoc => CONSENT_DOCS.some(doc => doc === value);
const isState = (value: unknown): value is ConsentState => value === "granted" || value === "withdrawn" || value === "none";

function decodeRow(value: unknown): ConsentRow | null {
  if (typeof value !== "object" || value === null) return null;
  const { doc, version, current_version, state, at }: Record<string, unknown> = Object.fromEntries(Object.entries(value));
  if (!isDoc(doc) || !isState(state) || typeof current_version !== "string") return null;
  return { doc, state, current_version, version: typeof version === "string" ? version : null, at: typeof at === "string" ? at : null };
}

/** Rows for documents this client knows; null when the body is not a list. */
export function decodeConsents(value: unknown): ConsentRow[] | null {
  if (!Array.isArray(value)) return null;
  return value.flatMap(item => decodeRow(item) ?? []);
}

async function readJson(path: string): Promise<unknown> {
  try {
    const response = await fetchWithAuth(`${API_URL}/api/v1/${path}`);
    return response.ok ? await response.json() : null;
  } catch {
    return null;
  }
}

/** Documents the signed-in user must accept again; null when the read failed. */
export async function readConsentsRequired(): Promise<string[] | null> {
  const body = await readJson("auth/me");
  if (typeof body !== "object" || body === null || !("consents_required" in body)) return null;
  const list = body.consents_required;
  return Array.isArray(list) ? list.filter((doc): doc is string => typeof doc === "string") : null;
}

export async function readConsents(): Promise<ConsentRow[] | null> {
  return decodeConsents(await readJson("users/me/consents"));
}

async function send(path: string, body?: unknown): Promise<boolean> {
  try {
    const response = await fetchWithAuth(`${API_URL}/api/v1/${path}`, {
      method: "POST", headers: { "Content-Type": "application/json" }, body: body === undefined ? undefined : JSON.stringify(body),
    });
    return response.ok;
  } catch {
    return false;
  }
}

export const acceptConsents = (docs: string[], lang: Locale) => send("users/me/consents", { docs, lang });
export const withdrawConsent = (doc: ConsentDoc) => send(`users/me/consents/${doc}/withdraw`);
