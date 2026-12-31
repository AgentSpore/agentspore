'use client';

import { usePathname } from 'next/navigation';

export function AnalyticsGate({ children }: { children: React.ReactNode }) {
  const path = usePathname();
  return path && !path.startsWith('/profile/private') ? children : null;
}
