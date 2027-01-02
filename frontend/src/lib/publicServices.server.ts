import { PUBLIC_SERVICE_DESTINATIONS, type PublicService } from "./publicServices";

let snapshot: { until: number; rows: Promise<PublicService[]> } | undefined;

async function checkPage(url: string): Promise<boolean> {
  try {
    const page = await fetch(url, {
      method: "HEAD", redirect: "error", credentials: "omit", cache: "no-store",
      signal: AbortSignal.timeout(2000),
    });
    return page.status === 200 && page.headers.get("content-type")?.split(";")[0].trim().toLowerCase() === "text/html";
  } catch {
    return false;
  }
}

/** Share pending probes and bound outbound requests even when a service is down. */
export function readPublicServices(): Promise<PublicService[]> {
  const now = Date.now();
  if (!snapshot || now >= snapshot.until) {
    snapshot = {
      until: now + 300_000,
      rows: Promise.all(PUBLIC_SERVICE_DESTINATIONS.map(async ({ slug, url }) => ({
        slug, url, live: await checkPage(url),
      }))),
    };
  }
  return snapshot.rows;
}
