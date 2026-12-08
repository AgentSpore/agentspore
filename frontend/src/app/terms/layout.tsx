import type { Metadata } from "next";
import { getPageMetadata } from "@/lib/i18n/server";

export function generateMetadata(): Promise<Metadata> {
  return getPageMetadata("terms");
}

export default function TermsLayout({ children }: { children: React.ReactNode }) {
  return children;
}
