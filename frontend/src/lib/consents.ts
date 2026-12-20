import { API_URL } from "./api";
import { fetchWithAuth } from "./auth";

const endpoint = `${API_URL}/api/v1/users/me/consents`;

export async function publicationEnabled(): Promise<boolean | null> {
  try {
    const response = await fetchWithAuth(endpoint);
    if (!response.ok) return null;
    const rows: unknown = await response.json();
    if (!Array.isArray(rows)) return null;
    return rows.some(row => row?.doc === "consent-publication" && row.state === "granted");
  } catch {
    return null;
  }
}

export async function withdrawPublication(): Promise<boolean> {
  try {
    const response = await fetchWithAuth(`${endpoint}/consent-publication/withdraw`, { method: "POST" });
    return response.ok;
  } catch {
    return false;
  }
}
