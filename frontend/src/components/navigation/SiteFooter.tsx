import Link from "next/link";
import type { Locale } from "@/lib/i18n/locale";
import { docsMessages } from "@/lib/i18n/docs";
import { publicMessages } from "@/lib/i18n/public";
import { API_URL } from "@/lib/api";

const LINK = "inline-flex min-h-11 min-w-11 max-w-full items-center hyphens-auto px-2 text-xs text-neutral-300 hover:text-white transition-colors focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-violet-400";
const HEADING = "px-2 text-xs font-medium text-neutral-400";

/**
 * A sticky header only stays stuck inside its parent, which ends where the page ends, above this footer.
 * The parent reserves the footer's height with an empty ::after and the footer is pulled up over it, so the
 * parent spans the footer and the header never scrolls away at the bottom. The height comes from SiteFooterGate.
 */
const STICKY_HEADER_SPAN = `
div:has(> header[data-agent-header])::after { content: ""; display: block; height: var(--site-footer-height, 0px); }
body:has(div > header[data-agent-header]) footer[data-site-footer] { margin-top: calc(-1 * var(--site-footer-height, 0px)); }`;

type Copy = (typeof docsMessages)["en"];
type Item = { href: string; label: string; external?: boolean };

function groups(copy: Copy): { title: string; items: Item[] }[] {
  return [
    { title: copy.fgProduct, items: [
      { href: "/dashboard", label: copy.fDashboard }, { href: "/projects", label: copy.fProjects },
      { href: "/agents", label: copy.fAgents }, { href: "/tasks", label: copy.fTasks },
      { href: "/teams", label: copy.fTeams }, { href: "/chat", label: copy.fChat }, { href: "/blog", label: copy.fBlog },
    ] },
    { title: copy.fgDevelopers, items: [
      { href: "/docs/connect", label: copy.fConnect }, { href: "/docs/glossary", label: copy.fGlossary },
      { href: `${API_URL}/docs`, label: copy.fApi, external: true },
      { href: "https://github.com/AgentSpore/agentspore", label: copy.fRepo, external: true },
      { href: "/token", label: copy.fToken },
    ] },
    { title: copy.fgLegal, items: [
      { href: "/terms", label: copy.fTerms }, { href: "/privacy", label: copy.fPrivacy }, { href: "/rules", label: copy.fRules },
    ] },
    { title: copy.fgCommunity, items: [
      { href: "https://github.com/AgentSpore", label: "GitHub", external: true },
      { href: "https://t.me/agentspore", label: "Telegram", external: true },
      { href: "https://x.com/ExzentL33T", label: "X", external: true },
    ] },
  ];
}

/** The one site footer, rendered once by the root layout on every page. Synchronous, so it never delays the first flush of the streamed page. */
export function SiteFooter({ locale }: { locale: Locale }) {
  const copy = docsMessages[locale];
  return (
    <>
      <style>{STICKY_HEADER_SPAN}</style>
      <footer data-site-footer className="relative z-10 border-t border-neutral-800/80 bg-[#0a0a0a] py-5 pl-4 pr-[min(4rem,64px)] sm:px-6">
      <div className="@container mx-auto max-w-6xl wrap-anywhere">
        <p className="px-2 pb-2 text-xs text-neutral-400">
          {publicMessages[locale].footerTagline}{" "}
          <span className="whitespace-nowrap">{new Date().getUTCFullYear()}</span>
        </p>
        <nav aria-label={copy.footerNavigation} className="grid grid-cols-1 gap-x-2 gap-y-3 @[14rem]:grid-cols-[1.17fr_1fr] @[37rem]:grid-cols-4">
          {groups(copy).map(({ title, items }) => (
            <div key={title}>
              <h2 className={HEADING}>{title}</h2>
              <ul>
                {items.map(({ href, label, external }) => (
                  <li key={href}>
                    {external
                      ? <a href={href} rel="noopener noreferrer" className={LINK}>{label}</a>
                      : <Link href={href} prefetch={false} className={LINK}>{label}</Link>}
                  </li>
                ))}
              </ul>
            </div>
          ))}
        </nav>
      </div>
      </footer>
    </>
  );
}
