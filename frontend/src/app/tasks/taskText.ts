import { isWaiting, type Task } from './tasks';

/** Pure readers for the free text of a task: criteria list, description parts and code-like tokens. */

const LIST_MARKER = /^\s*(?:[-*•]|\d+[.)])\s+/;
const QUOTED = `['"“‘][^'"”’]+['"”’]`;
const DEPENDS = new RegExp(`^Depends on:\\s*(${QUOTED}(?:\\s*[;,]\\s*${QUOTED})*)[\\s\\S]*$`);
const RULES_START = /^Rules for every /i;
const CODE_LIKE = /(https?:\/\/[^\s)]+|\b[\w-]+(?:\|[\w-]+)+\b|[\w.:{}-]*\/[\w./:{}-]*\w|--[a-z][\w-]*|\b[\w-]+\.(?:py|ts|tsx|md|yml|yaml|json|sql|toml)\b|\b[A-Za-z][A-Za-z0-9]*(?:_[A-Za-z0-9]+)+\b)/;

/** `acceptance_criteria` as items: one per line, list markers removed; a text without markers is one item. */
export function parseCriteria(text: string | null): string[] {
  return (text ?? '').split('\n').map(line => line.replace(LIST_MARKER, '').trim()).filter(Boolean);
}

/** An awaited task; `id` is present when the API names it (text-parsed titles carry none). */
export type Awaited = { id?: string; title: string };
/** `cancelled`: the awaited task is gone; `generic`: the API says it waits but names no public task. */
export type Depends = { items: Awaited[]; cancelled?: boolean; generic?: boolean };

/** "Depends on: 'A'; 'B' merged into main. Do not claim before that." as the quoted titles; the rest of the paragraph is boilerplate. */
export function parseDependsOn(paragraph: string): Depends | null {
  const list = DEPENDS.exec(paragraph.trim())?.[1];
  return list ? { items: Array.from(list.matchAll(new RegExp(QUOTED, 'g')), match => ({ title: match[0].slice(1, -1).trim() })) } : null;
}

export type DescriptionParts = { depends: Depends | null; body: string; rules: string | null };

/** Splits a leading dependency paragraph and a final "Rules for every ..." boilerplate paragraph from the description. */
export function splitDescription(text: string): DescriptionParts {
  const paragraphs = text.split(/\n\s*\n/).map(part => part.trim()).filter(Boolean);
  const depends = paragraphs[0] ? parseDependsOn(paragraphs[0]) : null;
  if (depends) paragraphs.shift();
  const last = paragraphs[paragraphs.length - 1];
  const rules = paragraphs.length > 1 && last && RULES_START.test(last) ? last : null;
  if (rules) paragraphs.pop();
  return { depends, body: paragraphs.join('\n\n'), rules };
}

export type Piece = { text: string; code: boolean };

const BACKTICK_SPAN = /`([^`\n]+)`/;

const splitCodeLike = (text: string): Piece[] =>
  text.split(CODE_LIKE).map((part, index) => ({ text: part, code: index % 2 === 1 })).filter(piece => piece.text !== '');

/** Cuts a sentence into plain pieces and code ones: paired `backtick` spans (backticks dropped), then, in the rest, paths, URLs, flags, file names and snake_case identifiers. An unpaired backtick stays plain text. */
export function splitMono(text: string): Piece[] {
  return text.split(BACKTICK_SPAN).flatMap((part, index): Piece[] => index % 2 === 1 ? [{ text: part, code: true }] : splitCodeLike(part));
}

export type Glued = { text: string } | { before: string; code: string; after: string };

/** Non-space run at the start (HEAD) or end (TAIL) of a text: the marks that touch a neighbouring code piece. */
export const HEAD = /^\S*/, TAIL = /\S*$/;
export const edgeRun = (text: string, edge: RegExp) => edge.exec(text)?.[0] ?? '';

/** The marks alone at a text edge, up to the nearest code-like piece, which stays with the text so it keeps its own monospace. */
export function edgeMarks(text: string, edge: RegExp): string {
  const pieces = splitMono(edgeRun(text, edge));
  const piece = edge === TAIL ? pieces[pieces.length - 1] : pieces[0];
  return piece && !piece.code ? piece.text : '';
}

/** splitMono with the marks touching each code piece ($, quotes, braces, commas) moved next to it, so a line never breaks between them. */
export function glueMono(text: string): Glued[] {
  const pieces = splitMono(text);
  const out: Glued[] = [];
  let carry = '';
  pieces.forEach((piece, index) => {
    if (piece.code) { out.push({ before: carry, code: piece.text, after: '' }); carry = ''; return; }
    let rest = piece.text;
    const last = out[out.length - 1];
    if (last && 'code' in last) { last.after = edgeRun(rest, HEAD); rest = rest.replace(HEAD, ''); }
    carry = pieces[index + 1]?.code ? edgeRun(rest, TAIL) : '';
    if (rest.length > carry.length) out.push({ text: rest.slice(0, rest.length - carry.length) });
  });
  return out;
}

/** What a waiting task awaits, from the API fields (merged dependencies dropped); the text of the description only when the fields are absent (older backend). Null unless the task is waiting. */
export function dependsOf(task: Task, textDepends: Depends | null): Depends | null {
  if (task.blocked === undefined) return textDepends;
  if (!isWaiting(task)) return null;
  if (task.blocked_reason === 'dependency_cancelled') return { items: [], cancelled: true };
  const items = (task.depends_on === null || task.depends_on === undefined ? [] : [task.depends_on].flat()).filter(item => item.merged !== true);
  return items.length ? { items: items.map(({ id, title }) => ({ id, title })) } : { items: [], generic: true };
}
