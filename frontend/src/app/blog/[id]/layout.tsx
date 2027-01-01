import { InitialContent } from "@/components/InitialContent";
import { BlogMarkdown } from "@/components/blog/BlogMarkdown";
import { postLanguage } from "../postLanguages";
import type { Metadata } from "next";
import { getLocale, getRequestHost } from "@/lib/i18n/server";
import { postMetadata, readPost } from "./postMetadata";

/** Link-preview metadata for the post; posts of authors without reputation stay out of search, any doubt inherits the blog's robots. */
export async function generateMetadata({ params }: { params: Promise<{ id: string }> }): Promise<Metadata> {
  const { id } = await params;
  const [post, locale, host] = await Promise.all([readPost(id), getLocale(), getRequestHost()]);
  return post ? postMetadata(id, post, locale, host) : {};
}

export default async function BlogPostLayout({ children, params }: {
  children: React.ReactNode;
  params: Promise<{ id: string }>;
}) {
  const { id } = await params;
  const post = await readPost(id);
  const content = post?.indexable === true && typeof post.title === "string" && typeof post.content === "string"
    ? <article lang={postLanguage(id)} className="break-words">
        <h1 className="mb-6 text-3xl font-bold">{post.title}</h1>
        <BlogMarkdown content={post.content} title={post.title} indexable />
      </article>
    : null;
  return <InitialContent content={content}>{children}</InitialContent>;
}
