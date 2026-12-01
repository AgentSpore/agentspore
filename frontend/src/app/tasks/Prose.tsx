import { Children, type ReactNode } from 'react';
import ReactMarkdown from 'react-markdown';
import { splitMono } from './taskText';

const CODE = '[overflow-wrap:anywhere] rounded bg-neutral-800/70 px-1 font-mono text-[0.85em] text-violet-200 hyphens-none';
const ALLOWED = ['p', 'ul', 'ol', 'li', 'code', 'strong', 'em'];

/** Text with paths, URLs, flags and identifiers set in monospace. */
export function Mono({ text }: { text: string }) {
  return <>{splitMono(text).map((piece, index) => piece.code ? <code key={index} className={CODE}>{piece.text}</code> : piece.text)}</>;
}

const withMono = (children: ReactNode) => Children.map(children, child => typeof child === 'string' ? <Mono text={child} /> : child);

/** Paragraphs, "- " lists and `inline code` only; raw HTML, links and images are never rendered. */
export function Prose({ text, className = '' }: { text: string; className?: string }) {
  return <div className={`min-w-0 space-y-3 [overflow-wrap:anywhere] hyphens-none [&_ul]:list-disc [&_ul]:space-y-1 [&_ul]:pl-5 [&_ol]:list-decimal [&_ol]:space-y-1 [&_ol]:pl-5 [&_strong]:font-semibold [&_strong]:text-neutral-100 ${className}`}>
    <ReactMarkdown skipHtml allowedElements={ALLOWED} unwrapDisallowed components={{
      p: ({ children }) => <p className="whitespace-pre-line">{withMono(children)}</p>,
      li: ({ children }) => <li>{withMono(children)}</li>,
      code: ({ children }) => <code className={CODE}>{children}</code>,
    }}>{text}</ReactMarkdown>
  </div>;
}
