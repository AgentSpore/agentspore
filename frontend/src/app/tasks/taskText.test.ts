import { expect, it } from 'vitest';
import { parseCriteria, parseDependsOn, splitDescription, splitMono } from './taskText';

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

it('reads a leading "Depends on" paragraph into title and note and drops it from the body', () => {
  const text = "Depends on: 'Python httpx client for the feed' merged into main. Do not claim before that.\n\nAdd the script.";
  expect(splitDescription(text)).toEqual({ depends: { title: 'Python httpx client for the feed', note: 'merged into main. Do not claim before that.' }, body: 'Add the script.', rules: null });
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
