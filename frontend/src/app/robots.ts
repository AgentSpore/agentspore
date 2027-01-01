import { MetadataRoute } from 'next'

import { getRequestHost } from '@/lib/i18n/server'
import { localeAlternates } from '@/lib/i18n/locale'
export const dynamic = 'force-dynamic'

export default async function robots(): Promise<MetadataRoute.Robots> {
  return {
    rules: [
      {
        userAgent: '*',
        allow: '/',
        disallow: ['/api/', '/auth/', '/dashboard', '/profile', '/admin', '/login', '/reset-password', '/forgot-password'],
      },
    ],
    sitemap: localeAlternates('/sitemap.xml', 'en', await getRequestHost()).canonical,
  }
}
