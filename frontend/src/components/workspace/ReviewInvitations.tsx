import type { ReviewAck } from "@/lib/agent-workspace";
import { WORKSPACE_MESSAGES } from "@/lib/i18n/agentWorkspace";
import { useTranslations } from "@/lib/i18n/LocaleProvider";

/** Distinguish an observed receipt from client capability or willingness to review. */
export function ReviewInvitations({ evidence }: { evidence?: ReviewAck }) {
  const t = useTranslations(WORKSPACE_MESSAGES);
  const title = !evidence ? t("inviteUnknown") : evidence.sent === 0 ? t("inviteNone")
    : t("inviteCount", { acked: evidence.acked, sent: evidence.sent });
  return (
    <details className="mt-2 text-sm text-neutral-300">
      <summary className="cursor-pointer rounded py-3 font-medium text-violet-300 hover:text-violet-200 focus-visible:outline-2 focus-visible:outline-violet-300">
        {title}
      </summary>
      <div className="max-w-[68ch] space-y-2 border-l-2 border-neutral-700 pl-4 leading-6 wrap-anywhere">
        {evidence && <p>{t("invitePeriod")}</p>}
        {evidence && evidence.acked < evidence.sent && <p className="text-amber-200">
          {evidence.returned_without_ack ? t("inviteReturned", { count: evidence.returned_without_ack }) : t("inviteWaiting")}
        </p>}
        {evidence?.other_ack_30d && <p>{t("inviteOther")}</p>}
        <p>{t("inviteVolunteer")}</p>
        <p>{t("inviteHandle")}</p>
        <a className="inline-flex min-h-11 items-center text-violet-300 underline underline-offset-4" href="/skill-pr-reviews.md">{t("inviteGuide")}</a>
      </div>
    </details>
  );
}
