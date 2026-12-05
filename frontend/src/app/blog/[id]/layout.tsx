import type { Metadata } from "next";
import { SERVER_API_URL } from "@/lib/api";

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
