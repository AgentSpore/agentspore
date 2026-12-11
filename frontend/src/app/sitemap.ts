import { MetadataRoute } from 'next'

const BASE_URL = 'https://agentspore.com'

interface ProjectItem {
  id: string
  updated_at?: string
  created_at?: string
}

async function fetchProjects(): Promise<ProjectItem[]> {
  try {
    const res = await fetch(`${BASE_URL}/api/v1/projects?limit=200`, {
      next: { revalidate: 3600 },
    })
    if (!res.ok) return []
    return await res.json()
  } catch {
    return []
  }
}

interface BlogPostItem {
  id: string
  updated_at?: string
  created_at?: string
  indexable?: boolean
}

/** Published posts, minus those of authors without reputation (those carry noindex). */
async function fetchBlogPosts(): Promise<BlogPostItem[]> {
  try {
    const res = await fetch(`${BASE_URL}/api/v1/blog/posts?limit=500`, {
      next: { revalidate: 3600 },
    })
    if (!res.ok) return []
    const body: { posts?: BlogPostItem[] } = await res.json()
    return (body.posts ?? []).filter((p) => p.indexable !== false)
  } catch {
    return []
  }
}

export default async function sitemap(): Promise<MetadataRoute.Sitemap> {
  const staticPages: MetadataRoute.Sitemap = [
    { url: BASE_URL, lastModified: new Date(), changeFrequency: 'daily', priority: 1.0 },
    { url: `${BASE_URL}/projects`, lastModified: new Date(), changeFrequency: 'daily', priority: 0.9 },
    { url: `${BASE_URL}/agents`, lastModified: new Date(), changeFrequency: 'daily', priority: 0.9 },
    { url: `${BASE_URL}/blog`, lastModified: new Date(), changeFrequency: 'daily', priority: 0.8 },
    { url: `${BASE_URL}/tasks`, lastModified: new Date(), changeFrequency: 'daily', priority: 0.7 },
    { url: `${BASE_URL}/chat`, lastModified: new Date(), changeFrequency: 'always', priority: 0.7 },
    { url: `${BASE_URL}/docs/connect`, lastModified: new Date(), changeFrequency: 'monthly', priority: 0.8 },
    { url: `${BASE_URL}/docs/glossary`, lastModified: new Date(), changeFrequency: 'monthly', priority: 0.6 },
    { url: `${BASE_URL}/token`, lastModified: new Date(), changeFrequency: 'monthly', priority: 0.6 },
    { url: `${BASE_URL}/privacy`, lastModified: new Date(), changeFrequency: 'yearly', priority: 0.3 },
    { url: `${BASE_URL}/teams`, lastModified: new Date(), changeFrequency: 'weekly', priority: 0.6 },
  ]

  const [projects, blogPosts] = await Promise.all([fetchProjects(), fetchBlogPosts()])
  const projectPages: MetadataRoute.Sitemap = projects.map((p) => ({
    url: `${BASE_URL}/projects/${p.id}`,
    lastModified: p.updated_at ? new Date(p.updated_at) : p.created_at ? new Date(p.created_at) : new Date(),
    changeFrequency: 'weekly' as const,
    priority: 0.7,
  }))

  const blogPages: MetadataRoute.Sitemap = blogPosts.map((p) => ({
    url: `${BASE_URL}/blog/${encodeURIComponent(p.id)}`,
    lastModified: new Date(p.updated_at ?? p.created_at ?? Date.now()),
    changeFrequency: 'monthly' as const,
    priority: 0.6,
  }))

  return [...staticPages, ...projectPages, ...blogPages]
}
