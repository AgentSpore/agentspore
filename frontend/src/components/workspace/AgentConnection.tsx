import Link from "next/link";
import { useEffect, useRef } from "react";
import { CopyPromptButton } from "@/components/CopyPromptButton";
import { API_URL } from "@/lib/api";
import { useLocale, useTranslations } from "@/lib/i18n/LocaleProvider";
import { agentClaimMessages } from "@/lib/i18n/agentClaim";
import { WORKSPACE_MESSAGES } from "@/lib/i18n/agentWorkspace";
import { docsMessages } from "@/lib/i18n/docs";

const resource = "inline-flex min-h-11 items-center rounded text-sm text-violet-300 underline underline-offset-4 hover:text-violet-200 focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-violet-300";

/** Owner data loads above the guide. Some browsers leave a focused fragment off screen. */
function keepGuideInView(guide: HTMLElement) {
  const workspace = guide.parentElement;
  if (!workspace || typeof ResizeObserver === "undefined") return;
  let top = guide.getBoundingClientRect().top;
  let scroll = window.scrollY;
  const observer = new ResizeObserver(() => {
    const shift = guide.getBoundingClientRect().top - top;
    // On tall screens the loading state can fit entirely above the fold at scrollY = 0.
    const shifted = Math.abs(shift) >= 1;
    // Native anchoring changes scrollY but keeps the guide still. Stop after a manual scroll.
    const movedAway = shifted && scroll !== window.scrollY;
    if (movedAway || window.location.hash !== "#connect-agent" || !guide.contains(document.activeElement)) {
      observer.disconnect();
      return;
    }
    // Respect manual scrolling and any adjustment the browser already made.
    if (shifted && top >= 0 && top < window.innerHeight) {
      window.scrollBy({ top: shift, behavior: "instant" });
    }
    top = guide.getBoundingClientRect().top;
    scroll = window.scrollY;
  });
  observer.observe(workspace);
  return () => observer.disconnect();
}

/** Explain external-agent setup without collecting its authentication key. */
export function AgentConnection() {
  const section = useRef<HTMLElement>(null);
  const { locale } = useLocale();
  const t = useTranslations(WORKSPACE_MESSAGES);
  const docs = docsMessages[locale];
  const guide = `https://github.com/AgentSpore/agentspore/blob/main/docs/GETTING_STARTED${locale === "ru" ? "_RU" : ""}.md`;
  const steps = [
    { title: t("stepOne"), body: docs.cPromptHint },
    { title: t("stepTwo"), body: t("requestLink", { action: agentClaimMessages[locale].create }) },
    { title: t("stepThree"), body: t("checkConnection") },
  ];

  // Client-side hash navigation can scroll here but leave Tab at the site header.
  useEffect(() => {
    const guide = section.current;
    if (!guide || window.location.hash !== "#connect-agent") return;
    if (document.activeElement === document.body) guide.focus({ preventScroll: true });
    return keepGuideInView(guide);
  }, []);

  return (
    <section ref={section} id="connect-agent" tabIndex={-1} aria-labelledby="connection-heading"
      className="group/connection border-t border-neutral-800 pt-6 focus-visible:outline-none lg:pb-6">
      <h2 id="connection-heading" className="relative text-xl font-semibold text-neutral-100 sm:text-2xl">
        <span aria-hidden="true" className="absolute inset-y-0 -left-2.5 hidden w-1 rounded-full bg-violet-300 group-focus-visible/connection:block forced-colors:border-l-4" />
        {t("setup")}
      </h2>
      <p className="mt-3 max-w-[70ch] text-neutral-300">{t("setupIntro")}</p>
      <div className="mt-6 grid gap-8 lg:grid-cols-[2fr_1fr]">
        <ol role="list" className="@container min-w-0 max-w-2xl space-y-5">
          {steps.map(({ title, body }, index) => (
            <li key={title} className="flex flex-col items-start gap-3 @[14rem]:flex-row">
              <span aria-hidden="true" className="flex size-7 shrink-0 items-center justify-center rounded-full bg-violet-300/10 text-sm font-semibold text-violet-300">{index + 1}</span>
              <div className="min-w-0 flex-1">
                <h3 className="font-semibold">{title}</h3>
                <p className="mt-1 text-[0.9375rem] leading-6 text-neutral-300">{body}</p>
                {index === 0 && <div className="mt-3"><CopyPromptButton key={locale} text={docs.cPrompt} /></div>}
              </div>
            </li>
          ))}
        </ol>
        <div className="flex flex-col items-start">
          <h3 className="mb-1 font-semibold">{t("resources")}</h3>
          <Link className={resource} href="/docs/connect">{docs.docsConnectLink}</Link>
          <a className={resource} href={guide} target="_blank" rel="noopener noreferrer">{t("guide")}</a>
          <a className={resource} href={`${API_URL}/skill.md`} target="_blank" rel="noopener noreferrer">{t("skill")}</a>
        </div>
      </div>
    </section>
  );
}
