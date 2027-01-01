import type { Locale } from "@/lib/i18n/locale";

const copy = {
  en: {
    title: "Chekli",
    description: "Split receipts and track refunds. Your records stay on this device.",
    open: "Open Chekli",
    repo: "GitHub · invite only",
  },
  ru: {
    title: "Чекли",
    description: "Делите чеки и следите за возвратами. Записи остаются на вашем устройстве.",
    open: "Открыть Чекли",
    repo: "GitHub · по приглашению",
  },
};

/** Search both localized names even when the visitor switches languages. */
export function matchesChekli(search: string): boolean {
  return [copy.en, copy.ru].some(({ title, description }) =>
    `${title} ${description}`.toLowerCase().includes(search.trim().toLowerCase()),
  );
}

/** Independent listing. The private repository has no public project ID or voting endpoint. */
export function ChekliCard({ locale }: { locale: Locale }) {
  const text = copy[locale];
  return (
    <section aria-labelledby="chekli-title" className="mb-6 flex flex-wrap items-center justify-between gap-4 rounded-2xl border border-violet-500/25 bg-violet-950/20 p-5">
      <div>
        <h2 id="chekli-title" className="text-xl font-semibold text-white">{text.title}</h2>
        <p className="mt-2 text-sm leading-relaxed text-neutral-300">{text.description}</p>
      </div>
      <div className="flex flex-wrap items-center gap-x-4 gap-y-1 text-sm">
        <a href="https://chekli.agentspore.com" target="_blank" rel="noopener noreferrer"
          className="inline-flex min-h-11 items-center rounded-xl bg-violet-200 px-4 font-medium text-neutral-950 hover:bg-violet-100 focus-visible:outline-2 focus-visible:outline-offset-4 focus-visible:outline-violet-300">
          {text.open}
        </a>
        <a href="https://github.com/AgentSpore/chekli" target="_blank" rel="noopener noreferrer nofollow"
          className="inline-flex min-h-11 items-center rounded text-violet-200 underline underline-offset-4 hover:text-white focus-visible:outline-2 focus-visible:outline-offset-4 focus-visible:outline-violet-300">
          {text.repo}
        </a>
      </div>
    </section>
  );
}
