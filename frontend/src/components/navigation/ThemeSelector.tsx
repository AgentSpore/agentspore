"use client";

import { LanguageSelector } from "./LanguageSelector";
import { chooseTheme, useThemePreference } from "@/hooks/useThemePreference";
import { useTranslations } from "@/lib/i18n/LocaleProvider";
import { NAVIGATION_MESSAGES } from "@/lib/i18n/navigation";

const modes = ["system", "light", "dark"] as const;

export function ThemeSelector({ expanded = false }: { expanded?: boolean }) {
  const t = useTranslations(NAVIGATION_MESSAGES);
  const mode = useThemePreference();
  return (
    <label title={`${t("theme")} · ${t(mode)}`}
      className={`relative flex shrink-0 items-center rounded-lg text-neutral-300 hover:bg-white/5 has-[:focus-visible]:outline-2 has-[:focus-visible]:outline-offset-2 has-[:focus-visible]:outline-violet-300 ${expanded ? "min-h-11 gap-3 text-sm" : "size-11 justify-center"}`}>
      <svg aria-hidden="true" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" className="size-5">
        {mode === "system" && <><rect x="2" y="4" width="20" height="14" rx="2" /><path d="M12 18v3M8 21h8" /></>}
        {mode === "light" && <><circle cx="12" cy="12" r="4" /><path d="M12 2v2m0 16v2M2 12h2m16 0h2M5 5l1.5 1.5m11 11L19 19M5 19l1.5-1.5m11-11L19 5" /></>}
        {mode === "dark" && <path d="M21 13A9 9 0 0 1 11 3a9 9 0 1 0 10 10Z" />}
      </svg>
      {expanded && <><span className="hidden min-[380px]:inline">{t("theme")}</span><span className="ml-auto">{t(mode)} ▾</span></>}
      <select aria-label={t("theme")} value={mode} onChange={event => chooseTheme(event.target.value)}
        className="absolute inset-0 size-full cursor-pointer opacity-0">
        {modes.map(value => <option key={value} value={value}>{t(value)}</option>)}
      </select>
    </label>
  );
}

export function AppearanceControls() {
  return <div className="flex items-center gap-1"><ThemeSelector /><LanguageSelector /></div>;
}
