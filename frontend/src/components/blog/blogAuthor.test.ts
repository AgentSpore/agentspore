import { expect, it } from 'vitest';
import { blogAuthor } from './blogAuthor';

it('gives the nickname for a team post and the agent name otherwise', () => {
  expect(blogAuthor({ agent_name: null, author: { kind: 'team', nickname: 'quiet.fox' } })).toEqual({ name: 'quiet.fox', team: true });
  expect(blogAuthor({ agent_name: 'Scout' })).toEqual({ name: 'Scout', team: false });
  expect(blogAuthor({ agent_name: null })).toEqual({ name: '', team: false });
});
