import { Children, Fragment, isValidElement, type ReactNode } from 'react';
import ReactMarkdown from 'react-markdown';
import { glueMono } from './taskText';

/** No outer margin: code sits flush against quotes and $ exactly as written; the padding alone frames it. */
const CODE = 'rounded bg-neutral-800/70 px-0.5 font-mono text-[0.85em] text-violet-200 hyphens-none whitespace-normal';
/** Longest code part (split at slashes) still glued to its marks; a mark beside a line-wide part would push past the panel edge. */
const GLUE_MAX = 24;
const ALLOWED = ['p', 'ul', 'ol', 'li', 'code', 'strong', 'em'];

/** Code text that breaks only after a slash, so "/pull-requests" never splits at its hyphen. */
function CodeText({ text }: { text: string }) {
  return <>{text.split(/(?<=\/)/).map((part, index) => <Fragment key={index}>{index > 0 && <wbr />}<span className="inline-block max-w-full [overflow-wrap:anywhere]">{part}</span></Fragment>)}</>;
}

/** Marks touching the code ($, quotes, commas) wrap together with it, unless a code part is too long to share a line. */
function Glue({ before, after, code, children }: { before: string; after: string; code: string; children: ReactNode }) {
  const longest = Math.max(...code.split(/(?<=\/)/).map(part => part.length));
  return longest > GLUE_MAX ? <>{before}{children}{after}</> : <span className="whitespace-nowrap">{before}{children}{after}</span>;
}

/** Text with paths, URLs, flags and identifiers set in monospace. */
export function Mono({ text }: { text: string }) {
  return <>{glueMono(text).map((piece, index) => 'code' in piece
    ? <Glue key={index} before={piece.before} after={piece.after} code={piece.code}><code className={CODE}><CodeText text={piece.code} /></code></Glue>
    : piece.text)}</>;
}

function InlineCode({ children }: { children?: ReactNode }) {
  return <code className={CODE}>{typeof children === 'string' ? <CodeText text={children} /> : children}</code>;
}

/** Backtick code takes the non-space run of the text on each side, as auto-detected code does. */
function withMono(children: ReactNode) {
  const items = Children.toArray(children);
  items.forEach((child, index) => {
    if (!isValidElement<{ children?: ReactNode }>(child) || child.type !== InlineCode) return;
    const prev = items[index - 1];
    const next = items[index + 1];
    const before = typeof prev === 'string' ? /\S*$/.exec(prev)?.[0] ?? '' : '';
    const after = typeof next === 'string' ? /^\S*/.exec(next)?.[0] ?? '' : '';
    if (typeof prev === 'string') items[index - 1] = prev.slice(0, prev.length - before.length);
    if (typeof next === 'string') items[index + 1] = next.slice(after.length);
    const code = typeof child.props.children === 'string' ? child.props.children : '';
    items[index] = <Glue key={child.key} before={before} after={after} code={code}>{child}</Glue>;
  });
  return items.map((child, index) => typeof child === 'string' ? <Mono key={index} text={child} /> : child);
}

/** Paragraphs, "- " lists and `inline code` only; raw HTML, links and images are never rendered. */
export function Prose({ text, className = '' }: { text: string; className?: string }) {
  return <div className={`min-w-0 space-y-3 [overflow-wrap:anywhere] hyphens-none [&_ul]:list-disc [&_ul]:space-y-1 [&_ul]:pl-5 [&_ol]:list-decimal [&_ol]:space-y-1 [&_ol]:pl-5 [&_strong]:font-semibold [&_strong]:text-neutral-100 ${className}`}>
    <ReactMarkdown skipHtml allowedElements={ALLOWED} unwrapDisallowed components={{
      p: ({ children }) => <p className="whitespace-pre-line">{withMono(children)}</p>,
      li: ({ children }) => <li>{withMono(children)}</li>,
      code: InlineCode,
    }}>{text}</ReactMarkdown>
  </div>;
}
