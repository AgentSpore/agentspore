import { SERVER_API_URL } from "./api";
import type { Locale } from "./i18n/locale";

const FETCH_TIMEOUT_MS = 5000;

export const LEGAL_DOCS = ["terms", "privacy", "consent-processing", "consent-publication", "content-rules"] as const;
export type LegalDoc = (typeof LEGAL_DOCS)[number];

export interface LegalDocument {
  doc: string;
  lang: string;
  version: string;
  sha256: string;
  markdown: string;
}

/** Fetches a legal text on the server, never cached: operator details can change without a deploy. */
export async function fetchLegalDocument(doc: LegalDoc, locale: Locale): Promise<LegalDocument | null> {
  try {
    const response = await fetch(`${SERVER_API_URL}/api/v1/legal/${doc}?lang=${locale}`, { cache: "no-store", signal: AbortSignal.timeout(FETCH_TIMEOUT_MS) });
    if (!response.ok) return null;
    const body: LegalDocument = await response.json();
    return typeof body.markdown === "string" && typeof body.version === "string" ? body : null;
  } catch {
    return null;
  }
}
