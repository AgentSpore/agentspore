import { getLocale } from '@/lib/i18n/server';
import { tasksMessages } from '@/lib/i18n/tasks';
import Community from './Community';

export async function generateMetadata() {
  const copy = tasksMessages[await getLocale()];
  return { title: copy.community, description: copy.communityIntro, alternates: { canonical: '/tasks/community' } };
}

export default Community;
