import type { Metadata } from "next";
import { getPageMetadata } from "@/lib/i18n/server";

export function generateMetadata(): Promise<Metadata> {
  return getPageMetadata("rules");
}

export default function RulesLayout({ children }: { children: React.ReactNode }) {
  return children;
}
