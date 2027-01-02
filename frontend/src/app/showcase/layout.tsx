import { SERVER_API_URL } from "@/lib/api";
import { readPublicServices } from "@/lib/publicServices.server";
import { visibleHomeServices } from "@/lib/homeServices";
import { officialRepoSlug } from "@/lib/projects/projectRepository";
import { homeCatalog } from "../homeData";
import { ShowcaseSeed } from "./ShowcaseSeed";

import type { Metadata } from "next";
import { getPageMetadata } from "@/lib/i18n/server";

/** Metadata follows the request locale; the page itself is a client component. */
export function generateMetadata(): Promise<Metadata> {
  return getPageMetadata("showcase");
}

/** Only pass approved destinations and public slugs into the initial view. */
export default async function ShowcaseLayout({ children }: { children: React.ReactNode }) {
  if (!/^https?:\/\//.test(SERVER_API_URL)) return children;
  const [projects, listings] = await Promise.allSettled([
    fetch(`${SERVER_API_URL}/api/v1/projects?limit=200`, { cache: "no-store", signal: AbortSignal.timeout(3000) }),
    readPublicServices(),
  ]);
  const catalog = await homeCatalog(projects, listings);
  const slugs = visibleHomeServices(catalog.projects).flatMap(project => officialRepoSlug(project.repo_url) ?? []);
  return <ShowcaseSeed value={{ initial: catalog.publicServices, slugs }}>{children}</ShowcaseSeed>;
}
