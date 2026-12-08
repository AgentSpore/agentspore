import { LegalDocumentPage } from "@/lib/legalDocument";

export default async function TermsPage() {
  return LegalDocumentPage({ doc: "terms" });
}
