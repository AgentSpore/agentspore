import ReactMarkdown from "react-markdown";
import remarkGfm from "remark-gfm";
import { Header } from "@/components/navigation/Header";
import { getLocale } from "@/lib/i18n/server";
import { docsMessages } from "@/lib/i18n/docs";
import { fetchLegalDocument, type LegalDoc } from "@/lib/legal";

const LINK = "text-violet-300 underline underline-offset-2";

/** Raw HTML is skipped; links keep the default protocol filtering of react-markdown. */
const COMPONENTS = {
  h1: ({ children }: { children?: React.ReactNode }) => <h1 className="text-2xl font-semibold text-white sm:text-3xl">{children}</h1>,
  h2: ({ children }: { children?: React.ReactNode }) => <h2 className="mt-8 text-lg font-semibold text-white">{children}</h2>,
  h3: ({ children }: { children?: React.ReactNode }) => <h3 className="mt-5 text-base font-semibold text-white">{children}</h3>,
  p: ({ children }: { children?: React.ReactNode }) => <p className="mt-3 text-sm leading-6 text-neutral-300">{children}</p>,
  ul: ({ children }: { children?: React.ReactNode }) => <ul className="mt-3 list-disc space-y-1 pl-5 text-sm leading-6 text-neutral-300">{children}</ul>,
  ol: ({ children }: { children?: React.ReactNode }) => <ol className="mt-3 list-decimal space-y-1 pl-5 text-sm leading-6 text-neutral-300">{children}</ol>,
  a: ({ href, children }: { href?: string; children?: React.ReactNode }) => <a href={href} className={LINK}>{children}</a>,
  table: ({ children }: { children?: React.ReactNode }) => <div className="mt-3 overflow-x-auto"><table className="w-full border-collapse text-left text-sm text-neutral-300">{children}</table></div>,
  th: ({ children }: { children?: React.ReactNode }) => <th className="border border-neutral-800 px-3 py-2 font-semibold text-white">{children}</th>,
  td: ({ children }: { children?: React.ReactNode }) => <td className="border border-neutral-800 px-3 py-2 align-top">{children}</td>,
  code: ({ children }: { children?: React.ReactNode }) => <code className="rounded bg-neutral-800/70 px-1 font-mono text-[0.85em] text-violet-200">{children}</code>,
};

/** Server-rendered page for one legal document in the visitor's language. */
export async function LegalDocumentPage({ doc }: { doc: LegalDoc }) {
  const locale = await getLocale();
  const copy = docsMessages[locale];
  const document = await fetchLegalDocument(doc, locale);
  const versionLabel = document && `${copy.legalVersion} ${document.version}`;
  const embeddedVersion = versionLabel && document?.markdown.split("\n", 3)[2]?.startsWith(`${versionLabel}.`);
  return (
    <div className="min-h-screen bg-neutral-950 text-neutral-100">
      <Header />
      <main id="main-content" tabIndex={-1} className="mx-auto max-w-3xl px-4 py-8 sm:py-12">
        {document ? (
          <>
            {!embeddedVersion && <p className="mb-4 text-xs text-neutral-400">{versionLabel}</p>}
            <ReactMarkdown skipHtml remarkPlugins={[remarkGfm]} components={COMPONENTS}>{document.markdown}</ReactMarkdown>
          </>
        ) : (
          <div role="alert">
            <h1 className="text-2xl font-semibold text-white">{copy.legalErrorTitle}</h1>
            <p className="mt-3 text-sm leading-6 text-neutral-300">{copy.legalErrorBody}</p>
          </div>
        )}
      </main>
    </div>
  );
}
