import { Children, Fragment, isValidElement, type ReactNode } from 'react';
import ReactMarkdown from 'react-markdown';
import { HEAD, TAIL, edgeMarks, glueMono } from './taskText';

/** No outer margin: code sits flush against quotes and $ exactly as written; the padding alone frames it. No ligatures: Geist Mono draws "--" leftward over the space before a flag. */
const CODE = 'rounded bg-neutral-800/70 px-0.5 font-mono text-[0.85em] [font-variant-ligatures:none] text-violet-200 hyphens-none whitespace-normal';
/** Longest code part (split at slashes) kept whole; a longer part flows inline and breaks anywhere, so the marks glued to it never push past the panel edge. */
const GLUE_MAX = 24;
const ALLOWED = ['p', 'ul', 'ol', 'li', 'code', 'strong', 'em'];

/** Code text that breaks only after a slash, so "/pull-requests" never splits at its hyphen. */
function CodeText({ text }: { text: string }) {
  return <>{text.split(/(?<=\/)/).map((part, index) => <Fragment key={index}>{index > 0 && <wbr />}<span className="inline-block max-w-full [overflow-wrap:anywhere]">{part}</span></Fragment>)}</>;
}

/** Marks touching the code ($, quotes, commas) wrap together with it. */
function Glue({ before, after, code, children }: { before: string; after: string; code: string; children: ReactNode }) {
  const longest = Math.max(...code.split(/(?<=\/)/).map(part => part.length));
  return <span className={longest > GLUE_MAX ? 'whitespace-nowrap [&_code_span]:inline' : 'whitespace-nowrap'}>{before}{children}{after}</span>;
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

/** Backtick code takes the marks touching it on each side, as auto-detected code does. */
function withMono(children: ReactNode) {
  const items = Children.toArray(children);
  const take = (at: number, edge: RegExp) => {
    const item = items[at];
    if (typeof item !== 'string') return '';
    const mark = edgeMarks(item, edge);
    items[at] = edge === TAIL ? item.slice(0, item.length - mark.length) : item.slice(mark.length);
    return mark;
  };
  items.forEach((child, index) => {
    if (!isValidElement<{ children?: ReactNode }>(child) || child.type !== InlineCode) return;
    const before = take(index - 1, TAIL), after = take(index + 1, HEAD);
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
