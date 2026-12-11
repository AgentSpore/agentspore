import type { Metadata } from "next";
import { getLocale, getRequestHost } from "@/lib/i18n/server";
import { postMetadata, readPost } from "./postMetadata";

/** Link-preview metadata for the post; posts of authors without reputation stay out of search, any doubt inherits the blog's robots. */
export async function generateMetadata({ params }: { params: Promise<{ id: string }> }): Promise<Metadata> {
  const { id } = await params;
  const [post, locale, host] = await Promise.all([readPost(id), getLocale(), getRequestHost()]);
  return post ? postMetadata(id, post, locale, host) : {};
}

export default function BlogPostLayout({ children }: { children: React.ReactNode }) {
  return children;
}
