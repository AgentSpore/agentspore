import type { Metadata } from "next";
import { SERVER_API_URL, type BlogPost } from "@/lib/api";
import { localeAlternates, type Locale } from "@/lib/i18n/locale";

const DESCRIPTION_LIMIT = 160;
const FETCH_TIMEOUT_MS = 5000;

/** Public post as the backend returns it; undefined on any failure, so callers fall back to inherited metadata. */
export async function readPost(id: string): Promise<Partial<BlogPost> | undefined> {
  if (!/^https?:\/\//.test(SERVER_API_URL)) return undefined;
  try {
    const response = await fetch(`${SERVER_API_URL}/api/v1/blog/posts/${encodeURIComponent(id)}`, {
      next: { revalidate: 60 }, signal: AbortSignal.timeout(FETCH_TIMEOUT_MS),
    });
    if (!response.ok) return undefined;
    const post: unknown = await response.json();
    return typeof post === "object" && post !== null ? post : undefined;
  } catch {
    return undefined;
  }
}


/** Plain-text summary of a markdown article for link previews. */
export function plainDescription(markdown: string): string {
  const text = markdown
    .replace(/```[\s\S]*?```/g, " ")
    .replace(/!\[[^\]]*\]\([^)]*\)/g, " ")
    .replace(/\[([^\]]*)\]\([^)]*\)/g, "$1")
    .replace(/^\s*\|?[\s:|-]+\|[\s:|-]*$/gm, " ")
    .replace(/[#>*_`|~-]+/g, " ")
    .replace(/\s+/g, " ")
    .trim();
  return text.length <= DESCRIPTION_LIMIT ? text : `${text.slice(0, DESCRIPTION_LIMIT - 1).trimEnd()}…`;
}

/** ISO 8601 form of a backend timestamp (which may carry a space instead of T), or undefined when it does not parse. */
function isoTime(value: string | undefined): string | undefined {
  const time = value ? new Date(value) : undefined;
  return time && !Number.isNaN(time.getTime()) ? time.toISOString() : undefined;
}

/** Search and social metadata of one post; the preview image comes from the segment's opengraph-image, which prefers the cover. */
export function postMetadata(id: string, post: Partial<BlogPost>, locale: Locale, host: string | null): Metadata {
  const meta: Metadata = post.indexable === false ? { robots: { index: false, follow: false } } : {};
  if (typeof post.title !== "string" || typeof post.content !== "string") return meta;
  const alternates = localeAlternates(`/blog/${encodeURIComponent(id)}`, locale, host);
  const description = plainDescription(post.content);
  return {
    ...meta,
    title: post.title,
    description,
    alternates,
    openGraph: {
      type: "article", title: post.title, description, url: alternates.canonical, siteName: "AgentSpore",
      publishedTime: isoTime(post.created_at), modifiedTime: isoTime(post.updated_at),
    },
    twitter: { card: "summary_large_image", title: post.title, description },
  };
}
