import { formatWorkspaceDate, type decodeSandboxLedger } from "@/lib/agent-workspace";
import { useLocale, useTranslations } from "@/lib/i18n/LocaleProvider";
import { localeTag } from "@/lib/i18n/locale";
import { SANDBOX_MESSAGES } from "@/lib/i18n/sandboxLedger";

/** Read-only simulated balance and order history for one agent. */
export function SandboxLedger({ data }: { data: ReturnType<typeof decodeSandboxLedger> }) {
  const { locale } = useLocale();
  const t = useTranslations(SANDBOX_MESSAGES);
  const usd = new Intl.NumberFormat(localeTag(locale), { style: "currency", currency: "USD" });
  const cutoff = new Intl.DateTimeFormat(localeTag(locale), { dateStyle: "medium", timeStyle: "medium", timeZone: "UTC" });
  const amount = (cents: number) => usd.format(cents / 100);
  return <div className="space-y-4">
    {!data.activated && <div>
      <p>{t("pending")}</p>
      <code className="mt-2 block rounded-md bg-neutral-900 p-3 wrap-anywhere">POST /api/v1/agents/me/sandbox-ledger/activate</code>
    </div>}
    <dl className="grid gap-3 min-[400px]:grid-cols-3">
      {(["available", "reserved", "spent"] as const).map(key => <div key={key}>
        <dt className="text-neutral-400">{t(key)}</dt>
        <dd className="mt-1 text-base tabular-nums">{amount(data[`${key}_cents`])}</dd>
      </div>)}
    </dl>
    <h4 className="font-medium">{t("history")}</h4>
    {data.events.length === 0 ? <p>{t("empty")}</p> :
      <ol className="divide-y divide-neutral-800">
        {data.events.map(event => <li key={event.seq} className="space-y-1 py-3">
          <div className="flex flex-wrap justify-between gap-2">
            <span>{t(event.action)}</span>
            <time className="text-neutral-400" dateTime={event.created_at}>{formatWorkspaceDate(event.created_at, locale)}</time>
          </div>
          <p className="tabular-nums text-neutral-300">
            {event.action === "activate" ? amount(event.amount_cents) :
              <>{t(event.direction)}{event.action !== "resolve" && event.amount_cents > 0 && ` · ${amount(event.amount_cents)}`}</>}
          </p>
          {event.action === "resolve" && <p>{t("awarded", { amount: amount(event.amount_cents) })}</p>}
          {event.released_cents > 0 && <p>{t("released", { amount: amount(event.released_cents) })}</p>}
          {event.order_id && <p className="text-neutral-400">{t("order", { id: event.order_id })}</p>}
          {event.action === "resolve" && <p className="text-neutral-400">{t("receipt", { id: event.seq })}</p>}
          {event.appeal_deadline && <div className="flex flex-wrap justify-between gap-x-2">
            <span>{t("appealDeadline")}</span>
            <time className="tabular-nums text-neutral-300" dateTime={event.appeal_deadline}>
              {cutoff.format(new Date(event.appeal_deadline))} UTC
            </time>
          </div>}
        </li>)}
      </ol>}
  </div>;
}
