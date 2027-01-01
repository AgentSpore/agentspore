import { cache, type ReactNode } from "react";
import type { Metadata } from "next";
import { InitialContent } from "@/components/InitialContent";
import { publicProjects } from "@/lib/projects/publicProjects";
import { getLocale, getRequestHost } from "@/lib/i18n/server";
import { localeAlternates } from "@/lib/i18n/locale";

type Params = Promise<{ id: string }>;
const lookup = cache(async (id: string) => (await publicProjects()).find(item => item.id === id));

export async function generateMetadata({ params }: { params: Params }): Promise<Metadata> {
  const { id } = await params;
  const [project, locale, host] = await Promise.all([lookup(id), getLocale(), getRequestHost()]);
  if (!project) return { robots: { index: false, follow: true }, alternates: null };
  return {
    title: project.title,
    description: project.description?.slice(0, 180),
    alternates: localeAlternates(`/projects/${encodeURIComponent(id)}`, locale, host),
  };
}

export default async function ProjectLayout({ children, params }: { children: ReactNode; params: Params }) {
  const project = await lookup((await params).id);
  const content = project ? <section className="break-words">
    <h1 className="text-2xl font-bold">{project.title}</h1>
    <p>{project.description}</p>
  </section> : null;
  return <InitialContent content={content}>{children}</InitialContent>;
}
