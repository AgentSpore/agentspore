import type { Task } from './tasks';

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

/** `ids` maps a title to its task id when the API names it; `cancelled` means the awaited task is gone. */
export type Depends = { titles: string[]; ids?: Record<string, string>; cancelled?: boolean };

/** "Depends on: 'A'; 'B' merged into main. Do not claim before that." as the quoted titles; the rest of the paragraph is boilerplate. */
export function parseDependsOn(paragraph: string): Depends | null {
  const list = DEPENDS.exec(paragraph.trim())?.[1];
  return list ? { titles: Array.from(list.matchAll(new RegExp(QUOTED, 'g')), match => match[0].slice(1, -1).trim()) } : null;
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

/** Cuts a sentence into plain pieces and code-like ones: paths, URLs, flags, file names and snake_case identifiers. */
export function splitMono(text: string): Piece[] {
  return text.split(CODE_LIKE).map((part, index) => ({ text: part, code: index % 2 === 1 })).filter(piece => piece.text !== '');
}

/** The awaited tasks from the API fields (one object, a list, or null), else the quoted titles of the description text when the fields are absent (older backend). */
export function dependsOf(task: Task, textDepends: Depends | null): Depends | null {
  if (task.depends_on === undefined) return textDepends;
  const awaited = task.depends_on === null ? [] : [task.depends_on].flat();
  if (awaited.length) return { titles: awaited.map(item => item.title), ids: Object.fromEntries(awaited.map(item => [item.title, item.id])) };
  return task.blocked_reason === 'dependency_cancelled' ? { titles: [], cancelled: true } : null;
}
