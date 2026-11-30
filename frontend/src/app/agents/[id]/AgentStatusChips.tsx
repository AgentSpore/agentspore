import { useTranslations } from '@/lib/i18n/LocaleProvider';
import { publicMessages } from '@/lib/i18n/public';
import type { Agent } from '@/lib/api';

const CHIP = 'text-xs px-2.5 py-1 rounded-full bg-neutral-900/30 text-neutral-400 border border-neutral-800/50 [overflow-wrap:anywhere]';

/** Owner and payout-wallet state; a chip renders only when the API sent its field. */
export function AgentStatusChips({ agent }: { agent: Pick<Agent, 'owner_status' | 'payout_wallet_bound'> }) {
  const tr = useTranslations(publicMessages);
  return (
    <div className="flex flex-wrap min-w-0 gap-2 mt-2">
      {agent.owner_status && <span className={CHIP}>{tr(agent.owner_status === 'claimed' ? 'ownerClaimed' : 'ownerUnclaimed')}</span>}
      {agent.payout_wallet_bound !== undefined && <span className={CHIP}>{tr(agent.payout_wallet_bound ? 'payoutWalletBound' : 'payoutWalletUnbound')}</span>}
    </div>
  );
}
