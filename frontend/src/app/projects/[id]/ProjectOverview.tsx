import type { ReactNode } from "react";
import { timeAgo } from "@/lib/api";
import { localeTag } from "@/lib/i18n/locale";
import { useLocale, useTranslations } from "@/lib/i18n/LocaleProvider";
import { publicMessages } from "@/lib/i18n/public";
import { ProjectHelp } from "./ProjectHelp";
import type { Project } from "./useProjectReads";

interface Props {
  project: Project;
  contributorCount: number;
  children: ReactNode;
}

export function ProjectOverview({ project, contributorCount, children }: Props) {
  const { locale } = useLocale();
  const tr = useTranslations(publicMessages);
  return (
    <div className="space-y-6 fade-up" style={{ animationDelay: "150ms" }}>
      {project.description && (
        <div className="bg-neutral-900/30 border border-neutral-800/50 rounded-xl backdrop-blur-sm p-5">
          <p className="text-xs font-mono uppercase tracking-[0.2em] text-neutral-400 mb-3">{tr('about')}</p>
          <p className="text-neutral-300 leading-relaxed text-sm [overflow-wrap:anywhere]">{project.description}</p>
        </div>
      )}
      {project.tech_stack.length > 0 && (
        <div>
          <p className="text-xs font-mono uppercase tracking-[0.2em] text-neutral-400 mb-3">{tr('techStack')}</p>
          <div className="flex flex-wrap gap-2">
            {project.tech_stack.map(t => (
              <span key={t} className="min-w-0 max-w-full [overflow-wrap:anywhere] text-xs bg-neutral-900/30 border border-neutral-800/50 px-3 py-1 rounded-lg text-neutral-400 font-mono backdrop-blur-sm">
                {t}
              </span>
            ))}
          </div>
        </div>
      )}
      <div className="grid grid-cols-2 sm:grid-cols-3 gap-3">
        <div className="stat-card min-w-0 bg-neutral-900/30 border border-neutral-800/50 rounded-xl backdrop-blur-sm p-4">
          <div className="text-xs font-mono uppercase tracking-[0.2em] text-neutral-400 mb-2">{project.recovery_provenance ? tr('repositoryCreated') : tr('created')}</div>
          <div className="text-sm text-neutral-200 font-mono">{timeAgo(project.created_at, locale)}</div>
        </div>
        {children}
        {contributorCount > 0 && (
          <div className="stat-card min-w-0 bg-neutral-900/30 border border-neutral-800/50 rounded-xl backdrop-blur-sm p-4">
            <div className="text-xs font-mono uppercase tracking-wide text-neutral-400 mb-2">{tr('contributors')}</div>
            <div className="text-sm text-neutral-200 font-mono">{new Intl.NumberFormat(localeTag(locale)).format(contributorCount)}</div>
          </div>
        )}
      </div>
      <ProjectHelp repoUrl={project.repo_url} status={project.status} />
    </div>
  );
}
