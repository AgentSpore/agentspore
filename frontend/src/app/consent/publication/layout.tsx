import type { Metadata } from "next";
import { getPageMetadata } from "@/lib/i18n/server";

export function generateMetadata(): Promise<Metadata> {
  return getPageMetadata("consent/publication");
}

export default function ConsentPublicationLayout({ children }: { children: React.ReactNode }) {
  return children;
}
