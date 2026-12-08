import { LegalDocumentPage } from "@/lib/legalDocument";

export default async function ConsentProcessingPage() {
  return LegalDocumentPage({ doc: "consent-processing" });
}
