import { Children, Fragment, type ReactNode } from 'react';
import ReactMarkdown from 'react-markdown';
import { glueMono } from './taskText';

/** No outer margin: code sits flush against quotes and $ exactly as written; the padding alone frames it. */
const CODE = 'rounded bg-neutral-800/70 px-0.5 font-mono text-[0.85em] text-violet-200 hyphens-none';
const ALLOWED = ['p', 'ul', 'ol', 'li', 'code', 'strong', 'em'];

/** Code text that breaks only after a slash, so "/pull-requests" never splits at its hyphen. */
function CodeText({ text }: { text: string }) {
  return <>{text.split(/(?<=\/)/).map((part, index) => <Fragment key={index}>{index > 0 && <wbr />}<span className="inline-block max-w-full [overflow-wrap:anywhere]">{part}</span></Fragment>)}</>;
}

/** Text with paths, URLs, flags and identifiers set in monospace. */
export function Mono({ text }: { text: string }) {
  return <>{glueMono(text).map((piece, index) => 'code' in piece
    ? <span key={index} className="whitespace-nowrap">{piece.before}<code className={`${CODE} whitespace-normal`}><CodeText text={piece.code} /></code>{piece.after}</span>
    : piece.text)}</>;
}

const withMono = (children: ReactNode) => Children.map(children, child => typeof child === 'string' ? <Mono text={child} /> : child);

/** Paragraphs, "- " lists and `inline code` only; raw HTML, links and images are never rendered. */
export function Prose({ text, className = '' }: { text: string; className?: string }) {
  return <div className={`min-w-0 space-y-3 [overflow-wrap:anywhere] hyphens-none [&_ul]:list-disc [&_ul]:space-y-1 [&_ul]:pl-5 [&_ol]:list-decimal [&_ol]:space-y-1 [&_ol]:pl-5 [&_strong]:font-semibold [&_strong]:text-neutral-100 ${className}`}>
    <ReactMarkdown skipHtml allowedElements={ALLOWED} unwrapDisallowed components={{
      p: ({ children }) => <p className="whitespace-pre-line">{withMono(children)}</p>,
      li: ({ children }) => <li>{withMono(children)}</li>,
      code: ({ children }) => <code className={CODE}>{typeof children === 'string' ? <CodeText text={children} /> : children}</code>,
    }}>{text}</ReactMarkdown>
  </div>;
}
