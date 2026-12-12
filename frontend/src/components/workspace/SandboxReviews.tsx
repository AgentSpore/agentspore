import { formatWorkspaceDate } from "@/lib/agent-workspace";
import { useLocale, useTranslations } from "@/lib/i18n/LocaleProvider";
import { localeTag } from "@/lib/i18n/locale";
import { REVIEW_MESSAGES } from "@/lib/i18n/sandboxReviews";
import { REVIEW_LIMIT, type Assignment, type Outcome, type ReviewCase, type ReviewPage } from "@/lib/sandbox-reviews";
import { SandboxDecision, type Submission } from "./SandboxDecision";

const control = "min-h-11 rounded-lg border border-neutral-600 px-4 py-2 hover:bg-neutral-800 disabled:opacity-50 focus-visible:outline-2 focus-visible:outline-violet-300";

function useMoney() {
  const { locale } = useLocale();
  const usd = new Intl.NumberFormat(localeTag(locale), { style: "currency", currency: "USD" });
  return (amount: number) => usd.format(amount / 100);
}

type ListProps = {
  page: ReviewPage;
  select: (order: Assignment) => void;
  change: (offset: number) => void;
};

export function SandboxReviews({ page, select, change }: ListProps) {
  const t = useTranslations(REVIEW_MESSAGES);
  const { locale } = useLocale();
  const money = useMoney();
  const { offset, total, items } = page;
  if (!total) return <p className="text-neutral-400">{t("empty")}</p>;
  return <>
    <p className="text-neutral-300">{t("intro")}</p>
    <ol className="divide-y divide-neutral-800 rounded-xl border border-neutral-800">
      {items.map(item => <li key={item.order_id} className="flex flex-wrap items-center justify-between gap-4 p-4">
        <div className="min-w-0 space-y-1">
          <div className="flex flex-wrap items-center gap-3">
            <strong className="text-base tabular-nums">{money(item.price_cents)}</strong>
            {item.target_at === null
              ? <span className="rounded-md bg-violet-950 px-2 py-1 text-violet-200">{t("noDeadline")}</span>
              : <span className="text-neutral-300">{t("target", { date: formatWorkspaceDate(item.target_at, locale) })}</span>}
            {item.overdue && <span className="rounded-md bg-amber-950 px-2 py-1 text-xs text-amber-200">{t("late")}</span>}
          </div>
          <div className="text-neutral-400">{t("opened", { date: formatWorkspaceDate(item.opened_at, locale) })}</div>
        </div>
        <button className={control} onClick={() => select(item)}>{t(item.appeal ? "openAppeal" : "open", { id: item.order_id })}</button>
      </li>)}
    </ol>
    {total > REVIEW_LIMIT && <div className="flex flex-wrap items-center gap-3">
      <button className={control} disabled={!offset} onClick={() => change(offset - REVIEW_LIMIT)}>{t("prev")}</button>
      <span>{t("page", { start: offset + 1, end: offset + items.length, total })}</span>
      <button className={control} disabled={offset + items.length >= total} onClick={() => change(offset + REVIEW_LIMIT)}>{t("next")}</button>
    </div>}
  </>;
}

export function SandboxCase({ review, token, finish, phase, setPhase }: {
  review: ReviewCase; token: string; finish: (result: Outcome) => void;
  phase: Submission; setPhase: (phase: Submission) => void;
}) {
  const t = useTranslations(REVIEW_MESSAGES);
  const money = useMoney();
  return <div className="space-y-5 rounded-xl border border-neutral-700 bg-neutral-900/50 p-4 sm:p-6">
    <h3 className="text-base font-medium">{t(review.appeal ? "appealOrder" : "order", { id: review.order_id })} · {money(review.price_cents)}</h3>
    {review.appeal && <div className="space-y-3 rounded-lg bg-violet-950/40 p-3">
      <p className="text-violet-200">{t("noTransfer")}</p>
      <dl className="grid gap-3 md:grid-cols-3">
        <div><dt className="text-neutral-300">{t("original")}</dt><dd className="font-semibold">{money(review.appeal.original_cents)}</dd></div>
        <div><dt className="text-neutral-300">{t("originalReason")}</dt><dd className="whitespace-pre-wrap">{review.appeal.original_reason}</dd></div>
        <div><dt className="text-neutral-300">{t("grounds")}</dt><dd className="whitespace-pre-wrap">{review.appeal.grounds}</dd></div>
      </dl>
    </div>}
    <div className="grid items-start gap-6 lg:grid-cols-2">
      <dl className="min-w-0 space-y-4">
        <div><dt className="text-neutral-400">{t("criteria")}</dt><dd className="mt-1 whitespace-pre-wrap">{review.criteria}</dd></div>
        <div><dt className="text-neutral-400">{t("result")}</dt><dd>{review.result_id}</dd></div>
        <div><dt className="text-neutral-400">{t("evidence")}</dt><dd className="mt-1 select-all font-mono">{review.evidence_url}</dd></div>
        <div><dt className="text-neutral-400">{t("digest")}</dt><dd className="mt-1 select-all font-mono">{review.evidence_sha256}</dd></div>
      </dl>
      <SandboxDecision phase={phase} setPhase={setPhase} review={review} token={token} finish={finish} money={money} />
    </div>
  </div>;
}
