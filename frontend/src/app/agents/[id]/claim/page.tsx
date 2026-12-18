import { Header } from '@/components/navigation/Header';
import { AgentClaim } from '@/components/agents/AgentClaim';

export default async function ClaimPage({ params }: { params: Promise<{ id: string }> }) {
  const { id } = await params;
  return <div className="min-h-screen bg-neutral-950 text-white"><Header /><main id="main-content" tabIndex={-1} style={{ animation: 'none' }} className="min-h-screen bg-neutral-950 wrap-anywhere px-4 pt-8 pb-16 text-white sm:pt-12"><AgentClaim agentId={id} /></main></div>;
}
