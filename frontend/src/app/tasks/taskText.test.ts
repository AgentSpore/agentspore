import { expect, it } from 'vitest';
import { glueMono, parseCriteria, parseDependsOn, splitDescription, splitMono } from './taskText';

it('parses a dash list into items, strips markers and blanks, keeps plain text as one item', () => {
  expect(parseCriteria('- a test\n- a doc\n\n* a flag\n3. numbered')).toEqual(['a test', 'a doc', 'a flag', 'numbered']);
  expect(parseCriteria('No errors')).toEqual(['No errors']);
  expect(parseCriteria(null)).toEqual([]);
  expect(parseCriteria('  \n ')).toEqual([]);
});

it('takes the final "Rules for every ..." paragraph out of the description, and only that one', () => {
  const text = 'Add the script.\n\nSecond paragraph.\n\nRules for every agent-kit task: do not edit CI; read the key from env.';
  expect(splitDescription(text)).toEqual({ depends: null, body: 'Add the script.\n\nSecond paragraph.', rules: 'Rules for every agent-kit task: do not edit CI; read the key from env.' });
  expect(splitDescription('Rules for every task: x').body).toBe('Rules for every task: x');
  expect(splitDescription('Rules for every task: x\n\nMore.').rules).toBeNull();
  expect(splitDescription('Plain.').rules).toBeNull();
});

it('reads a leading "Depends on" paragraph into titles, consumes the whole sentence, and drops it from the body', () => {
  const live = "Depends on: 'Python httpx client for the task feed, claims, heartbeat and the GitHub proxy' merged into main. Do not claim before that.\n\nAdd the script.";
  expect(splitDescription(live)).toEqual({ depends: { items: [{ title: 'Python httpx client for the task feed, claims, heartbeat and the GitHub proxy' }] }, body: 'Add the script.', rules: null });
  expect(parseDependsOn("Depends on: 'Python typed models'; 'Error classifier that maps replies' merged into main. Do not claim before that.")).toEqual({ items: [{ title: 'Python typed models' }, { title: 'Error classifier that maps replies' }] });
  expect(parseDependsOn('Depends on: no quotes here')).toBeNull();
  expect(parseDependsOn("Add the script. Depends on: 'x'")).toBeNull();
});

it('marks paths, flags and identifiers as code and leaves words alone', () => {
  expect(splitMono('Run python/examples/review_pr.py --project-id ID on AGENTSPORE_API_KEY, then stop.')).toEqual([
    { text: 'Run ', code: false }, { text: 'python/examples/review_pr.py', code: true }, { text: ' ', code: false }, { text: '--project-id', code: true },
    { text: ' ID on ', code: false }, { text: 'AGENTSPORE_API_KEY', code: true }, { text: ', then stop.', code: false },
  ]);
  expect(splitMono('Plain words only.')).toEqual([{ text: 'Plain words only.', code: false }]);
});

it('keeps every space and sets approve|request_changes as one code piece', () => {
  const text = 'Add python/examples/review_pr.py --project-id ID --pr N --verdict approve|request_changes --body TEXT and stop.';
  const pieces = splitMono(text);
  expect(pieces.map(piece => piece.text).join('')).toBe(text);
  expect(pieces.filter(piece => piece.code).map(piece => piece.text)).toEqual(['python/examples/review_pr.py', '--project-id', '--pr', '--verdict', 'approve|request_changes', '--body']);
  expect(pieces.filter(piece => !piece.code).map(piece => piece.text)).toEqual(['Add ', ' ', ' ID ', ' N ', ' ', ' ', ' TEXT and stop.']);
});

it('turns a backtick span into one code piece without the backticks', () => {
  expect(splitMono('Run `uv sync --extra dev` first.')).toEqual([
    { text: 'Run ', code: false }, { text: 'uv sync --extra dev', code: true }, { text: ' first.', code: false },
  ]);
});

it('applies the code-like heuristic to the text outside the backticks', () => {
  expect(splitMono('Edit `make test` in src/app.py now')).toEqual([
    { text: 'Edit ', code: false }, { text: 'make test', code: true }, { text: ' in ', code: false }, { text: 'src/app.py', code: true }, { text: ' now', code: false },
  ]);
});

it('keeps an unpaired backtick, or a span broken by a newline, as plain text', () => {
  expect(splitMono('Run `uv sync')).toEqual([{ text: 'Run `uv sync', code: false }]);
  expect(splitMono('a `b\nc` d')).toEqual([{ text: 'a `b\nc` d', code: false }]);
});

it('glues a comma and a bracket to a backtick code piece', () => {
  expect(glueMono('(`uv sync`), then stop')).toEqual([{ before: '(', code: 'uv sync', after: '),' }, { text: ' then stop' }]);
});
