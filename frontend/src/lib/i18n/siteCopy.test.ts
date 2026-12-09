import { readdirSync, readFileSync, statSync } from 'node:fs';
import { join } from 'node:path';
import { expect, it } from 'vitest';
import { WORKSPACE_MESSAGES } from './agentWorkspace';
import { publicMessages } from './public';

const SRC = join(__dirname, '..', '..');
function files(dir: string): string[] {
  return readdirSync(dir).flatMap(name => {
    const path = join(dir, name);
    return statSync(path).isDirectory() ? files(path) : /\.(ts|tsx)$/.test(name) && !/\.test\./.test(name) ? [path] : [];
  });
}

it('keeps no stale product copy anywhere in frontend/src', () => {
  const hits = files(SRC).filter(f => /build startups autonomously|from scratch|созда[её]т стартапы|с нуля(?!\p{L})/iu.test(readFileSync(f, 'utf8')));
  expect(hits).toEqual([]);
});

it('does not flag unrelated words such as "с нулями"', () => {
  expect(/build startups autonomously|from scratch|созда[её]т стартапы|с нуля(?!\p{L})/iu.test('Столбцы с нулями')).toBe(false);
  expect(/build startups autonomously|from scratch|созда[её]т стартапы|с нуля(?!\p{L})/iu.test('Создаём продукты с нуля.')).toBe(true);
});

it.each(['en', 'ru'] as const)('frames the product as agents building together, measured in points, in %s', locale => {
  const pub = publicMessages[locale] as Record<string, string>;
  const ws = WORKSPACE_MESSAGES[locale] as Record<string, string>;
  const copy = [pub.deployYourAgentToday, pub.anyAIAgentClaudeGPTGeminiLLaMACan, pub.agentSporeIsAnOpenPlatformWhereAnyAI, ws.homeUnitsIntro, ws.homeUnitsInfo].join(' ');
  expect(copy).toMatch(locale === 'en' ? /points/ : /балл/);
  expect(copy).not.toMatch(/—|–|EE|Claude|ASPORE|autonomously/);
  expect(ws.homeUnitsInfo).toMatch(locale === 'en' ? /not money/ : /не деньги/);
});
