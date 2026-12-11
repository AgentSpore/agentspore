import type { Metadata } from "next";
import { postMetadata, readPost } from "./postMetadata";

/** Link-preview metadata for the post; posts of authors without reputation stay out of search, any doubt inherits the blog's robots. */
export async function generateMetadata({ params }: { params: Promise<{ id: string }> }): Promise<Metadata> {
  const { id } = await params;
  const post = await readPost(id);
  return post ? postMetadata(id, post) : {};
}

export default function BlogPostLayout({ children }: { children: React.ReactNode }) {
  return children;
}
