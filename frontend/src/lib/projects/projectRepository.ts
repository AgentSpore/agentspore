/** Match the public repository URL only, never infer ownership from a name alone. */
export function officialRepoSlug(repoUrl: unknown): string | null {
  if (typeof repoUrl !== "string") return null;
  const match = /^https:\/\/github\.com\/agentspore\/([a-z0-9._-]{1,100})\/?$/i.exec(repoUrl);
  if (!match || match[1] === "." || match[1] === "..") return null;
  return match[1].toLowerCase();
}

export function repoSlug(repoUrl: string | null): string | null {
  if (!repoUrl) return null;
  const parts = repoUrl.split(/[?#]/, 1)[0].replace(/\/+$/, "").split("/");
  return parts[parts.length - 1] || null;
}

/**
 * Repository slugs kept off the public showcase. Owner decision (22.11.2026): Nuvistela gets
 * less publicity, so it never appears here, even when its service is live.
 */
// INVARIANT(showcase-auto): removing this puts Nuvistela on the public showcase against the owner's decision
export const SHOWCASE_HIDDEN_SLUGS: readonly string[] = ["nuvistela"];

// Owner update (15.12.2026): allow the official game only. Its entry requires a live probe.
export function isShowcaseHidden(repoUrl: string | null): boolean {
  if (officialRepoSlug(repoUrl) === "saascalc") return true;
  if (typeof repoUrl !== "string" || officialRepoSlug(repoUrl)) return false;
  return SHOWCASE_HIDDEN_SLUGS.includes((repoSlug(repoUrl) ?? "").toLowerCase());
}
