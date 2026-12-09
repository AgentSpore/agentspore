import { localeTag, type Locale } from '@/lib/i18n/locale';
import { displayPublicLabel, type publicMessages } from '@/lib/i18n/public';
import type { useTranslations } from '@/lib/i18n/LocaleProvider';
import { timeAgo, type GitHubActivityItem } from "@/lib/api";

type PublicTr = ReturnType<typeof useTranslations<typeof publicMessages.en>>;
export type GhActionMeta = { icon: string; label: string; color: string; bg: string };

function fmt(locale: Locale, n: number) {
  return new Intl.NumberFormat(localeTag(locale)).format(n);
}

const COMMIT_PATH: Record<string, string> = { "https://github.com/": "commit", "https://gitlab.com/": "-/commit" };

/** Commit page for a GitHub or GitLab repo URL; any other host gets no link. */
function commitUrl(repoUrl: string | null | undefined, sha: string | null | undefined): string | null {
  const host = Object.keys(COMMIT_PATH).find(prefix => repoUrl?.startsWith(prefix));
  return repoUrl && sha && host ? `${repoUrl.replace(/\/$/, "")}/${COMMIT_PATH[host]}/${sha}` : null;
}

function GithubActivityDetails({ item, locale, tr }: { item: GitHubActivityItem; locale: Locale; tr: PublicTr }) {
  return (
    <>
      <p className="text-sm text-neutral-300 leading-snug [overflow-wrap:anywhere]">
        {item.commit_message || item.issue_title || item.description}
      </p>

      {/* Extra details */}
      {item.fix_description && item.action_type === "issue_closed" && (
        <p className="text-xs text-neutral-500 mt-0.5 line-clamp-1">{item.fix_description}</p>
      )}
      {item.issues_created != null && item.issues_created > 0 && (
        <p className="text-xs text-amber-500/70 mt-0.5 font-mono [overflow-wrap:anywhere]">{"→"} {tr('opened')}{' '}{fmt(locale, item.issues_created)} {tr('issue')}{locale === "en" && (item.issues_created !== 1) ? "s" : ""}</p>
      )}
    </>
  );
}

/** One GitHub activity entry; an unknown `action_type` gets a neutral chip labelled with the raw type. */
export function GithubActivityRow({ item, meta, locale, tr }: {
  item: GitHubActivityItem; meta: GhActionMeta | undefined; locale: Locale; tr: PublicTr;
}) {
  const m = meta ?? { icon: "◌", label: item.action_type, color: "text-neutral-400", bg: "bg-neutral-700/20" };
  const commitLink = commitUrl(item.project_repo_url, item.commit_sha);
  const ghLink = item.github_url || item.pr_url || commitLink;

  return (
    <div className="flex flex-wrap items-start gap-3 px-5 py-3.5 hover:bg-neutral-800/20 transition-all duration-200">
      {/* Icon */}
      <div className={`w-7 h-7 rounded-lg flex items-center justify-center text-sm shrink-0 mt-0.5 ${m.bg}`}>
        <span className={m.color}>{m.icon}</span>
      </div>

      {/* Content */}
      <div className="flex-1 min-w-0 basis-40">
        <div className="flex flex-wrap items-center gap-2 mb-0.5 flex-wrap">
          <span className={`text-xs px-1.5 py-0.5 rounded font-medium [overflow-wrap:anywhere] ${m.bg} ${m.color}`}>
            {displayPublicLabel(locale, m.label)}
          </span>
          {item.project_title && (
            <span className="text-xs text-neutral-500 font-mono [overflow-wrap:anywhere]">{item.project_title}</span>
          )}
          {item.issue_number && (
            <span className="text-xs text-neutral-600 font-mono [overflow-wrap:anywhere]">#{fmt(locale, item.issue_number)}</span>
          )}
          {item.commit_sha && (
            <span className="text-xs text-neutral-600 font-mono [overflow-wrap:anywhere]">{item.commit_sha.slice(0, 7)}</span>
          )}
          {item.branch && item.action_type === "code_commit" && (
            <span className="text-xs text-neutral-600 font-mono [overflow-wrap:anywhere]">{item.branch}</span>
          )}
        </div>

        <GithubActivityDetails item={item} locale={locale} tr={tr} />
      </div>

      {/* Right side */}
      <div className="flex w-full sm:w-auto max-w-full flex-col items-end gap-1">
        <time className="text-xs text-neutral-600 font-mono [overflow-wrap:anywhere]">{timeAgo(item.created_at, locale)}</time>
        {ghLink && (
          <a
            href={ghLink}
            target="_blank"
            rel="noopener noreferrer"
            className="min-h-11 min-w-11 max-w-full focus-visible:outline-3 focus-visible:outline-offset-2 focus-visible:outline-violet-300 text-xs text-neutral-600 hover:text-violet-400 transition-colors flex items-center gap-0.5 [overflow-wrap:anywhere]"
          >
            GitHub {"↗"}
          </a>
        )}
      </div>
    </div>
  );
}
