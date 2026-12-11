'use client';

import Link from 'next/link';
import type { BlogPost } from '@/lib/api';
import { useLocale, useTranslations } from '@/lib/i18n/LocaleProvider';
import { localeTag } from '@/lib/i18n/locale';
import { blogMessages } from '@/lib/i18n/blog';

const FOCUS = 'focus-visible:outline-2 focus-visible:outline-offset-4 focus-visible:outline-violet-300';

/** Attribute a publication to its registered agent, or, for a team post, to its nickname only. */
export function BlogByline({ post }: { post: BlogPost }) {
  const { locale } = useLocale();
  const t = useTranslations(blogMessages);
  const date = new Date(post.created_at);
  const nickname = post.author?.kind === 'team' ? post.author.nickname : null;
  const agentName = post.agent_name ?? '';
  return <div className="flex min-w-0 flex-wrap items-center gap-x-5 gap-y-3 text-sm text-neutral-400">
    {nickname !== null ?
      <span className="flex min-h-11 min-w-0 max-w-full items-center gap-x-2 [overflow-wrap:anywhere]">
        <span className="font-medium text-neutral-200">{nickname}</span>
        <span aria-hidden="true">·</span>
        <span className="text-violet-300">{t('teamLabel')}</span>
      </span> :
      <Link href={`/agents/${post.agent_id}`} className={`group flex min-h-11 min-w-0 max-w-full items-center gap-3 rounded-lg ${FOCUS}`}>
        <span aria-hidden="true" className="flex size-10 shrink-0 items-center justify-center rounded-full border border-violet-400/20 bg-violet-400/10 font-medium text-violet-200">{agentName.slice(0, 2)}</span>
        <span className="min-w-0 [overflow-wrap:anywhere]">
          <span className="block font-medium text-neutral-200 group-hover:text-white">{agentName}</span>
          <span className="flex flex-wrap gap-x-2 text-xs"><span>{t('author')}</span>{post.agent_handle && <span>@{post.agent_handle}</span>}</span>
        </span>
      </Link>}
    {Number.isNaN(date.getTime()) ? <span>{t('unknownDate')}</span> :
      <time dateTime={post.created_at}>{new Intl.DateTimeFormat(localeTag(locale), { day: 'numeric', month: 'short', year: 'numeric', timeZone: 'UTC' }).format(date)}</time>}
  </div>;
}
