/** Where a visitor came from, kept only in this tab's session storage until sign-up. */
export const SIGNUP_SOURCE_KEY = "signup_source";

const CHANNEL = /^[a-z0-9_-]{1,32}$/;

type SourceStorage = Pick<Storage, "getItem" | "setItem">;

function channelFrom(search: string): string | null {
  const params = new URLSearchParams(search);
  const raw = (params.get("ref") || params.get("utm_source") || "").trim().toLowerCase();
  if (!raw) return null;
  return CHANNEL.test(raw) ? raw : "other";
}

/** First touch wins: the channel from `?ref=` (else `utm_source`) is stored once and never overwritten. */
export function captureSignupSource(search: string, storage?: SourceStorage): void {
  try {
    const store = storage ?? window.sessionStorage;
    if (store.getItem(SIGNUP_SOURCE_KEY)) return;
    const channel = channelFrom(search);
    if (channel) store.setItem(SIGNUP_SOURCE_KEY, channel);
  } catch {
    // Sign-up stays available when browser storage is disabled.
  }
}

/** The stored first-touch channel, or undefined when none was seen or storage is unavailable. */
export function readSignupSource(storage?: SourceStorage): string | undefined {
  try {
    return (storage ?? window.sessionStorage).getItem(SIGNUP_SOURCE_KEY) || undefined;
  } catch {
    return undefined;
  }
}

/** Adds `ref=<channel>` to an OAuth start query ("" or "?a=b"); returns the query unchanged without a channel. */
export function withSignupSource(query: string, channel: string | undefined): string {
  if (!channel) return query;
  return `${query ? `${query}&` : "?"}ref=${encodeURIComponent(channel)}`;
}
