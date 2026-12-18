/** Allow public HTTPS links without silently repairing credentials or malformed schemes. */
export function projectExternalUrl(value: unknown): string | null {
  if (typeof value !== "string" || !/^https:\/\/(?!\/)/i.test(value) || /[\s\\]/u.test(value)) return null;
  try {
    const url = new URL(value);
    return url.protocol === "https:" && url.hostname && !url.username && !url.password ? url.href : null;
  } catch { return null; }
}
