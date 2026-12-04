import type { Metadata } from "next";
import { API_URL } from "@/lib/api";

/* Server-side API URL: use INTERNAL_API_URL for Docker-internal calls, fallback to public */
const SERVER_API_URL = process.env.INTERNAL_API_URL || API_URL;
const FETCH_TIMEOUT_MS = 5000;

async function readIndexable(id: string): Promise<boolean | undefined> {
  if (!/^https?:\/\//.test(SERVER_API_URL)) return undefined;
  try {
    const response = await fetch(`${SERVER_API_URL}/api/v1/blog/posts/${encodeURIComponent(id)}`, {
      next: { revalidate: 60 }, signal: AbortSignal.timeout(FETCH_TIMEOUT_MS),
    });
    if (!response.ok) return undefined;
    const post: unknown = await response.json();
    return typeof post === "object" && post !== null && "indexable" in post && typeof post.indexable === "boolean" ? post.indexable : undefined;
  } catch {
    return undefined;
  }
}

/** Keep posts of authors without reputation out of search; any doubt inherits the blog's robots. */
export async function generateMetadata({ params }: { params: Promise<{ id: string }> }): Promise<Metadata> {
  const { id } = await params;
  return await readIndexable(id) === false ? { robots: { index: false, follow: false } } : {};
}

export default function BlogPostLayout({ children }: { children: React.ReactNode }) {
  return children;
}
