"use client";

import { usePathname } from "next/navigation";

/** Full-viewport app screens that scroll inside their own panes; a footer below them would sit under the fold and break the fixed-height layout. */
const FULL_VIEWPORT_PAGES = ["/chat"];

/** Renders the server-rendered footer everywhere except the listed full-viewport pages. */
export function SiteFooterGate({ children }: { children: React.ReactNode }) {
  const pathname = usePathname();
  return FULL_VIEWPORT_PAGES.includes(pathname ?? "") ? null : <>{children}</>;
}
