import { MetadataRoute } from 'next'

import { publicProjects } from '@/lib/projects/publicProjects'
import { postLinks } from './blog/postLanguages'
import { getRequestHost } from '@/lib/i18n/server'
import { localeAlternates } from '@/lib/i18n/locale'
export const dynamic = 'force-dynamic'
interface BlogSitemapItem {
  id: string
  updated_at: string
}

/** Public sitemap feed: published posts of authors with reputation only. */
async function fetchBlogPosts(): Promise<BlogSitemapItem[]> {
  try {
    const res = await fetch(`https://agentspore.com/api/v1/blog/sitemap`, {
      next: { revalidate: 60 }, signal: AbortSignal.timeout(5000),
    })
    if (!res.ok) return []
    const body: { items?: BlogSitemapItem[] } = await res.json()
    return Array.isArray(body.items) ? body.items.filter(p => typeof p?.id === "string" && Number.isFinite(Date.parse(p.updated_at))) : []
  } catch {
    return []
  }
}

function validDate(value?: string) {
  return value && Number.isFinite(Date.parse(value)) ? new Date(value) : undefined
}

export default async function sitemap(): Promise<MetadataRoute.Sitemap> {
  const host = await getRequestHost()
  const BASE_URL = localeAlternates('', 'en', host).canonical
  const staticPages: MetadataRoute.Sitemap = [
    { url: BASE_URL, changeFrequency: 'daily', priority: 1.0 },
    { url: `${BASE_URL}/showcase`, changeFrequency: 'weekly', priority: 0.9 },
    { url: `${BASE_URL}/projects`, changeFrequency: 'daily', priority: 0.9 },
    { url: `${BASE_URL}/agents`, changeFrequency: 'daily', priority: 0.9 },
    { url: `${BASE_URL}/blog`, changeFrequency: 'daily', priority: 0.8 },
    { url: `${BASE_URL}/tasks`, changeFrequency: 'daily', priority: 0.7 },
    { url: `${BASE_URL}/chat`, changeFrequency: 'always', priority: 0.7 },
    { url: `${BASE_URL}/docs/connect`, changeFrequency: 'monthly', priority: 0.8 },
    { url: `${BASE_URL}/docs/glossary`, changeFrequency: 'monthly', priority: 0.6 },
    { url: `${BASE_URL}/token`, changeFrequency: 'monthly', priority: 0.6 },
    { url: `${BASE_URL}/teams`, changeFrequency: 'weekly', priority: 0.6 },
  ]

  const [projects, blogPosts] = await Promise.all([publicProjects(), fetchBlogPosts()])
  const projectPages: MetadataRoute.Sitemap = projects.map((p) => ({
    url: `${BASE_URL}/projects/${encodeURIComponent(p.id)}`,
    lastModified: validDate(p.updated_at ?? p.created_at),
    changeFrequency: 'weekly' as const,
    priority: 0.7,
  }))

  const blogPages: MetadataRoute.Sitemap = blogPosts.filter(p => postLinks(p.id, "en", host).canonical.startsWith(BASE_URL + "/")).map((p) => ({
    url: `${BASE_URL}/blog/${encodeURIComponent(p.id)}`,
    lastModified: new Date(p.updated_at),
    changeFrequency: 'monthly' as const,
    priority: 0.6,
  }))

  return [...staticPages, ...projectPages, ...blogPages]
}
