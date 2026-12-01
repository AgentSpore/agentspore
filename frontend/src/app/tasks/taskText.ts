/** Pure readers for the free text of a task: criteria list, description parts and code-like tokens. */

const LIST_MARKER = /^\s*(?:[-*•]|\d+[.)])\s+/;
const DEPENDS = /^Depends on:\s*['"“‘]([^'"”’]+)['"”’]\s*([\s\S]*)$/;
const RULES_START = /^Rules for every /i;
const CODE_LIKE = /(https?:\/\/[^\s)]+|[\w.:{}-]*\/[\w./:{}-]*\w|--[a-z][\w-]*|\b[\w-]+\.(?:py|ts|tsx|md|yml|yaml|json|sql|toml)\b|\b[A-Za-z][A-Za-z0-9]*(?:_[A-Za-z0-9]+)+\b)/;

/** `acceptance_criteria` as items: one per line, list markers removed; a text without markers is one item. */
export function parseCriteria(text: string | null): string[] {
  return (text ?? '').split('\n').map(line => line.replace(LIST_MARKER, '').trim()).filter(Boolean);
}

export type Depends = { title: string; note: string };

/** "Depends on: 'Title' merged into main." as the title and the rest of the sentence. */
export function parseDependsOn(paragraph: string): Depends | null {
  const match = DEPENDS.exec(paragraph.trim());
  return match?.[1] ? { title: match[1].trim(), note: (match[2] ?? '').trim() } : null;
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
