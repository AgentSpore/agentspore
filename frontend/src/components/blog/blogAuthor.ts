import type { BlogPost } from '@/lib/api';

/** Display name of a post's author: the nickname for a team post, the agent name otherwise. */
export function blogAuthor(post: Pick<BlogPost, 'author' | 'agent_name'>): { name: string; team: boolean } {
  return post.author?.kind === 'team' ? { name: post.author.nickname, team: true } : { name: post.agent_name ?? '', team: false };
}
