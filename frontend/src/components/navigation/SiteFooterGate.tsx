"use client";

import { useEffect, useRef } from "react";
import { usePathname } from "next/navigation";

/** Full-viewport app screens that scroll inside their own panes; a footer below them would sit under the fold and break the fixed-height layout. */
const FULL_VIEWPORT_PAGES = [/^\/chat$/, /^\/agents\/[^/]+\/chat$/];
const FOOTER_HEIGHT = "--site-footer-height";

/**
 * Renders the server-rendered footer everywhere except the listed full-viewport pages, and publishes its
 * height so the page wrapper can reserve the same space (see SiteFooter): that keeps each page's sticky
 * header stuck while the footer scrolls past.
 */
export function SiteFooterGate({ children }: { children: React.ReactNode }) {
  const pathname = usePathname();
  const hidden = FULL_VIEWPORT_PAGES.some(page => page.test(pathname ?? ""));
  const holder = useRef<HTMLDivElement>(null);
  useEffect(() => {
    const footer = holder.current?.querySelector("footer");
    if (!footer) return;
    const root = document.documentElement;
    const publish = () => root.style.setProperty(FOOTER_HEIGHT, `${footer.getBoundingClientRect().height}px`);
    publish();
    const observer = new ResizeObserver(publish);
    observer.observe(footer);
    return () => { observer.disconnect(); root.style.removeProperty(FOOTER_HEIGHT); };
  }, [hidden]);
  return hidden ? null : <div ref={holder} className="contents">{children}</div>;
}
