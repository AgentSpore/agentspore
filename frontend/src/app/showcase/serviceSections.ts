import { projectExternalUrl } from "@/lib/projects/projectExternalUrl";
import type { Project } from "@/lib/api";
import type { CuratedService } from "./curatedServices";
import { repoSlug } from "./descriptionText";

export interface ServiceSections {
  liveCurated: readonly CuratedService[];
  liveOther: Project[];
  archive: Project[];
}

/**
 * Repository slugs kept off the public showcase. Owner decision (22.11.2026): Nuvistela gets
 * less publicity, so it never appears here, even when its service is live.
 */
// INVARIANT(showcase-auto): removing this puts Nuvistela on the public showcase against the owner's decision
export const SHOWCASE_HIDDEN_SLUGS: readonly string[] = ["nuvistela"];

// Owner update (15.12.2026): allow the official game only. Its entry requires a live probe.
const officialGame = "https://github.com/agentspore/nuvistela";
export const isShowcaseHidden = (repoUrl: string | null): boolean =>
  repoUrl?.replace(/\/+$/, "").toLowerCase() !== officialGame &&
  SHOWCASE_HIDDEN_SLUGS.includes((repoSlug(repoUrl) ?? "").toLowerCase());

/**
 * Splits catalog projects by the backend health probe. While a non-empty
 * response carries `service_live` on no item (backend rollout), the curated services stay listed.
 */
export function splitServices(allProjects: readonly Project[], curated: readonly CuratedService[]): ServiceSections {
  const projects = allProjects.filter(project => !isShowcaseHidden(project.repo_url));
  const probed = projects.some(project => typeof project.service_live === "boolean");
  const curatedIds = new Set(curated.map(service => service.id));
  if (!probed && projects.length > 0) {
    return { liveCurated: curated.filter(service => !SHOWCASE_HIDDEN_SLUGS.includes(service.id)), liveOther: [], archive: projects.filter(project => !curatedIds.has(repoSlug(project.repo_url) ?? "")) };
  }
  const live = projects.filter(project =>
    project.service_live === true && project.status !== "archived" &&
    (curatedIds.has(repoSlug(project.repo_url) ?? "") || projectExternalUrl(project.deploy_url))
  );
  const liveProjects = new Set(live);
  const liveSlugs = new Set(live.map(project => repoSlug(project.repo_url) ?? ""));
  const liveCurated = curated.filter(service => liveSlugs.has(service.id));
  const shownCurated = new Set(liveCurated.map(service => service.id));
  return {
    liveCurated,
    liveOther: live.filter(project => !curatedIds.has(repoSlug(project.repo_url) ?? "")),
    archive: projects.filter(project => !liveProjects.has(project) && !shownCurated.has(repoSlug(project.repo_url) ?? "")),
  };
}
