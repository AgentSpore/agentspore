import { projectExternalUrl } from "@/lib/projects/projectExternalUrl";
import type { Project } from "@/lib/api";
import type { CuratedService } from "./curatedServices";
import { isShowcaseHidden, officialRepoSlug, SHOWCASE_HIDDEN_SLUGS } from "@/lib/projects/projectRepository";

type Listing = Pick<Project, "service_live" | "repo_url" | "deploy_url" | "status">;

export interface ServiceSections<T extends Listing = Project> {
  liveCurated: readonly CuratedService[];
  liveOther: T[];
  archive: T[];
}

/**
 * Splits catalog projects by the backend health probe. While a non-empty
 * response carries `service_live` on no item (backend rollout), the curated services stay listed.
 */
export function splitServices<T extends Listing>(allProjects: readonly T[], curated: readonly CuratedService[]): ServiceSections<T> {
  const projects = allProjects.filter(project => !isShowcaseHidden(project.repo_url));
  const probed = projects.some(project => typeof project.service_live === "boolean");
  const curatedIds = new Set(curated.map(service => service.id));
  if (!probed && projects.length > 0) {
    const archived = new Set(projects.filter(p => p.status === "archived").map(p => officialRepoSlug(p.repo_url)));
    const liveCurated = curated.filter(service => !SHOWCASE_HIDDEN_SLUGS.includes(service.id) && !archived.has(service.id));
    const shown = new Set(liveCurated.map(service => service.id));
    return {
      liveCurated,
      liveOther: [],
      archive: projects.filter(project => !shown.has(officialRepoSlug(project.repo_url) ?? "")),
    };
  }
  const live = projects.filter(project =>
    project.service_live === true && project.status !== "archived" &&
    (curatedIds.has(officialRepoSlug(project.repo_url) ?? "") || projectExternalUrl(project.deploy_url))
  );
  const liveProjects = new Set(live);
  const liveSlugs = new Set(live.map(project => officialRepoSlug(project.repo_url) ?? ""));
  const liveCurated = curated.filter(service => liveSlugs.has(service.id));
  const shownCurated = new Set(liveCurated.map(service => service.id));
  return {
    liveCurated,
    liveOther: live.filter(project => !curatedIds.has(officialRepoSlug(project.repo_url) ?? "")),
    archive: projects.filter(project => !liveProjects.has(project) && !shownCurated.has(officialRepoSlug(project.repo_url) ?? "")),
  };
}
