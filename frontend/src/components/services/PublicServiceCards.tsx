"use client";

import { usePolledResource } from "@/hooks/usePolledResource";
import { useLocale } from "@/lib/i18n/LocaleProvider";
import { publicServiceRows, type PublicService } from "@/lib/publicServices";

const chekli = {
  en: {
    name: "Chekli", label: "Shopping · Web service", action: "Open Chekli",
    description: "Split receipts evenly or assign items to each person.",
    unavailable: "Service availability unconfirmed",
  },
  ru: {
    name: "Чекли", label: "Покупки · Веб-сервис", action: "Открыть Чекли",
    description: "Разделите чек поровну или отметьте, кто за что платит.",
    unavailable: "Доступность сервиса не подтверждена",
  },
};

async function fetchListings(): Promise<unknown> {
  const response = await fetch("/public-services.json", { credentials: "omit", signal: AbortSignal.timeout(5000) });
  if (!response.ok) throw new Error("Public service status unavailable");
  return response.json();
}

/** Keep public status separate from project polling and suppress stale launch links. */
export function usePublicServices(initial?: PublicService[]) {
  const { data, error, loading } = usePolledResource(fetchListings, { intervalMs: 300_000 });
  const rows = publicServiceRows(loading ? initial : data);
  return error ? rows.map(row => ({ ...row, live: false })) : rows;
}

/** Search the approved bilingual copy without exposing repository metadata. */
export function matchesPublicService(service: PublicService, search: string) {
  const query = search.trim().toLowerCase();
  return service.slug === "chekli" && Object.values(chekli).some(({ name, description }) =>
    [name, description].some(value => value.toLowerCase().includes(query)));
}

/** A web service launches directly. No repository metadata is exposed. */
export function PublicServiceCards({ services }: { services: PublicService[] }) {
  const { locale } = useLocale();
  const copy = chekli[locale];
  return services.map(service => service.slug === "chekli" && (
    <article key={service.slug} className="flex min-w-0 flex-col items-start rounded-2xl border border-violet-500/20 bg-gradient-to-b from-violet-950/25 to-neutral-900/50 p-5">
      <p className="mb-2 text-xs text-neutral-300">{copy.label}</p>
      <h3 className="text-xl font-semibold tracking-tight text-white">{copy.name}</h3>
      <p className="mt-2 mb-4 text-sm leading-relaxed text-neutral-300">{copy.description}</p>
      <div className="mt-auto flex flex-wrap items-center gap-x-4 gap-y-1">
        {service.live ? (
          <a href={service.url} target="_blank" rel="noopener noreferrer"
            className="inline-flex min-h-11 items-center gap-2 rounded-xl bg-violet-300 px-4 py-2 text-sm font-semibold text-violet-950 hover:bg-violet-200 focus-visible:outline-2 focus-visible:outline-offset-4 focus-visible:outline-violet-300">
            {copy.action}<span aria-hidden="true">↗</span>
          </a>
        ) : <p className="text-sm text-neutral-300">{copy.unavailable}</p>}
      </div>
    </article>
  ));
}
