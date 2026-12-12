import { useEffect, useRef, useState } from "react";
import { useTranslations } from "@/lib/i18n/LocaleProvider";
import { REVIEW_MESSAGES } from "@/lib/i18n/sandboxReviews";
import { resolveReview, type Outcome, type ReviewCase } from "@/lib/sandbox-reviews";

const field = "mt-2 block w-full rounded-lg border border-neutral-600 bg-neutral-950 p-3 text-base focus-visible:outline-2 focus-visible:outline-violet-300";

export type Submission = "draft" | "saving" | "unknown" | "invalid";

type Props = {
  phase: Submission;
  setPhase: (phase: Submission) => void;
  review: ReviewCase;
  token: string;
  finish: (result: Outcome) => void;
  money: (cents: number) => string;
};

function cents(value: string, limit: number) {
  const match = /^(\d{1,2})(?:[.,](\d{1,2}))?$/.exec(value.trim());
  if (!match) return null;
  const amount = Number(match[1]) * 100 + Number((match[2] ?? "").padEnd(2, "0"));
  return amount <= limit ? amount : null;
}

function useSubmission({ token, review, finish, phase, setPhase }: Props) {
  const pending = useRef<AbortController | null>(null);
  const payload = useRef<string | null>(null);
  useEffect(() => () => pending.current?.abort(), []);
  async function send(amount: number, reason: string) {
    if (pending.current) return;
    const controller = new AbortController();
    pending.current = controller;
    setPhase("saving");
    try {
      payload.current ??= JSON.stringify({
        request_id: crypto.randomUUID(), reason, amount_cents: amount, evidence_sha256: review.evidence_sha256,
      });
      const outcome = await resolveReview(review, token, payload.current, controller.signal);
      if (controller.signal.aborted) return;
      if (outcome === "invalid") {
        payload.current = null;
        setPhase("invalid");
      } else finish(outcome);
    } catch {
      if (!controller.signal.aborted) setPhase("unknown");
    } finally {
      pending.current = null;
    }
  }
  return { phase, send };
}

function SubmitControl({ phase, malformed, valid, appeal }: {
  appeal: boolean;
  phase: Submission;
  malformed: boolean;
  valid: boolean;
}) {
  const t = useTranslations(REVIEW_MESSAGES);
  const labels = appeal
    ? { action: "recommend", retry: "retryRecommendation", saving: "savingRecommendation", unknown: "unknownRecommendation" } as const
    : { action: "submit", retry: "resend", saving: "saving", unknown: "unknown" } as const;
  return <>
    {(malformed || phase === "invalid") && <p role="alert" className="text-amber-200">{t("invalid")}</p>}
    {phase === "unknown" && <p role="alert" className="text-amber-200">{t(labels.unknown)}</p>}
    <button type="submit" className="min-h-11 rounded-lg bg-violet-300 px-4 py-2 font-semibold text-neutral-950 hover:bg-violet-200 disabled:opacity-50"
      disabled={!valid || phase === "saving"}>{t(phase === "unknown" ? labels.retry : phase === "saving" ? labels.saving : labels.action)}</button>
  </>;
}

function AwardPreview({ review, money, amount }: Pick<Props, "review" | "money"> & { amount: number }) {
  const t = useTranslations(REVIEW_MESSAGES);
  if (review.appeal) return <p className="rounded-lg bg-neutral-950 p-3 tabular-nums max-lg:pr-14">
    {t(amount === review.appeal.original_cents ? "uphold" : "adjust", { amount: money(amount) })}
  </p>;
  return <dl className="space-y-1 rounded-lg bg-neutral-950 p-3 tabular-nums max-lg:pr-14">
    <div className="flex flex-wrap justify-between gap-2"><dt>{t("seller")}</dt><dd>{money(amount)}</dd></div>
    <div className="flex flex-wrap justify-between gap-2"><dt>{t("buyer")}</dt><dd>{money(review.price_cents - amount)}</dd></div>
  </dl>;
}

export function SandboxDecision(props: Props) {
  const { review, money } = props;
  const labels = review.appeal
    ? { amount: "proposed", reason: "recommendReason", verify: "independent" } as const
    : { amount: "amount", reason: "reason", verify: "verify" } as const;
  const t = useTranslations(REVIEW_MESSAGES);
  const [value, setValue] = useState("");
  const [reason, setReason] = useState("");
  const [verified, setVerified] = useState(false);
  const { phase, send } = useSubmission(props);
  const amount = cents(value, review.price_cents);
  const malformed = reason.includes("\0");
  const valid = amount !== null && reason.trim().length > 0 && verified && !malformed;
  return <form className="space-y-4" onSubmit={event => {
    event.preventDefault();
    if (valid) void send(amount, reason.trim());
  }}>
    <fieldset className="space-y-4" disabled={phase === "saving" || phase === "unknown"}>
      <div>
        <label htmlFor="sandbox-award">{t(labels.amount)}</label>
        <input id="sandbox-award" className={field} required autoComplete="off" inputMode="decimal" value={value}
          onChange={event => setValue(event.target.value)} aria-invalid={value !== "" && amount === null} aria-describedby="sandbox-range" />
        <p id="sandbox-range" className={value && amount === null ? "mt-1 text-amber-200" : "mt-1 text-neutral-400"}>
          {t("range", { max: money(review.price_cents) })}
        </p>
      </div>
      <label className="block">{t(labels.reason)}
        <textarea className={field} autoComplete="off" required maxLength={2000} rows={3}
          aria-invalid={malformed} value={reason} onChange={event => setReason(event.target.value)} />
      </label>
      <label className="flex min-h-11 items-start gap-3">
        <input type="checkbox" className="mt-1 size-4 shrink-0 accent-violet-400" checked={verified} required
          onChange={event => setVerified(event.target.checked)} />
        {t(labels.verify)}
      </label>
    </fieldset>
    <div aria-live="polite">
      {amount !== null && <AwardPreview review={review} money={money} amount={amount} />}
    </div>
    <SubmitControl appeal={Boolean(review.appeal)} phase={phase} malformed={malformed} valid={valid} />
  </form>;
}
