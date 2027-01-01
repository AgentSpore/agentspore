"use client";

import { useSyncExternalStore } from "react";

const query = "(prefers-color-scheme: dark)";

function subscribe(refresh: () => void) {
  const media = window.matchMedia?.(query);
  const observer = new MutationObserver(refresh);
  observer.observe(document.documentElement, { attributeFilter: ["data-theme"] });
  media?.addEventListener?.("change", refresh);
  return () => {
    observer.disconnect();
    media?.removeEventListener?.("change", refresh);
  };
}

function isDark() {
  const mode = document.documentElement.dataset.theme;
  return mode ? mode === "dark" : window.matchMedia?.(query).matches ?? false;
}

/** For renderers that cannot use CSS color-scheme directly. */
export function useDarkTheme() {
  return useSyncExternalStore(subscribe, isDark, () => false);
}
