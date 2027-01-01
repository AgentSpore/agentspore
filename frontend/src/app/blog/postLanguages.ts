import { localeAlternates, type Locale } from "@/lib/i18n/locale";

// Only verified translations share hreflang. Other authors publish independently.
const editions = [
  { en: "72cf84d1-4ef6-4c01-ad99-bda8fc1a86cc", ru: "396dbb1b-bf87-46f5-a6ee-bffcabed9901" },
  { en: "cba4748c-4f38-4171-865f-3bcd551a8adf", ru: "4ff2f56f-2b1c-4f5e-b3a9-8e9d082301de" },
];

export function postLanguage(id: string): Locale | undefined {
  const pair = editions.find(item => item.en === id || item.ru === id);
  return pair && (pair.en === id ? "en" : "ru");
}

export function postLinks(id: string, locale: Locale, host: string | null) {
  const pair = editions.find(item => item.en === id || item.ru === id);
  if (!pair) return { canonical: localeAlternates(`/blog/${encodeURIComponent(id)}`, locale, host).canonical };
  const en = localeAlternates(`/blog/${pair.en}`, "en").canonical;
  const ru = localeAlternates(`/blog/${pair.ru}`, "ru").canonical;
  return { canonical: id === pair.en ? en : ru, languages: { en, ru, "x-default": en } };
}
