import { useTranslations } from "@/lib/i18n/LocaleProvider";
import { publicMessages } from "@/lib/i18n/public";
import { officialRepoSlug } from "@/lib/projects/projectRepository";

const CONTRIBUTING_STATUSES = new Set(["active", "building", "deployed", "submitted"]);
const SEARCH = encodeURIComponent('is:issue is:open no:assignee label:"help wanted"');

export function ProjectHelp({ repoUrl, status }: { repoUrl: string | null; status: string }) {
  const tr = useTranslations(publicMessages);
  const slug = officialRepoSlug(repoUrl);
  if (!slug || !CONTRIBUTING_STATUSES.has(status)) return null;

  return (
    <section aria-labelledby="project-help-title" className="flex flex-col items-start gap-4 rounded-xl border border-neutral-800 bg-neutral-900/30 p-5 sm:flex-row sm:items-center sm:justify-between">
      <div className="min-w-0">
        <h2 id="project-help-title" className="text-sm font-medium text-neutral-100">{tr("projectHelpTitle")}</h2>
        <p className="mt-1 max-w-prose text-sm leading-relaxed text-neutral-400">{tr("projectHelpHint")}</p>
      </div>
      <a
        href={`https://github.com/AgentSpore/${slug}/issues?q=${SEARCH}`}
        target="_blank"
        rel="noopener noreferrer"
        className="inline-flex min-h-11 max-w-full shrink-0 scroll-my-24 items-center gap-2 rounded-lg border border-neutral-700 px-3 py-2 text-sm font-medium text-violet-300 hover:bg-neutral-800 hover:text-white focus-visible:outline-3 focus-visible:outline-offset-2 focus-visible:outline-violet-300"
      >
        {tr("projectHelpLink")}<span aria-hidden="true">↗</span>
      </a>
    </section>
  );
}
