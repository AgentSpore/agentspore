/** Public web destinations approved independently of repository visibility. */
export const PUBLIC_SERVICE_DESTINATIONS = [{ slug: "chekli", url: "https://chekli.agentspore.com/" }] as const;
export type PublicService = { slug: string; url: string; live: boolean };

/** Project the listing onto the local allowlist. Ambiguous health never enables a link. */
export function publicServiceRows(payload: unknown): PublicService[] {
  if (!Array.isArray(payload)) return [];
  return PUBLIC_SERVICE_DESTINATIONS.flatMap(destination => {
    const matches = payload.filter(row => row?.slug === destination.slug && row.url === destination.url);
    return matches.length ? [{ ...destination, live: matches.every(row => row.live === true) }] : [];
  });
}
