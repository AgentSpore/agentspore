"use client";

import { useEffect, useSyncExternalStore } from "react";

const key = "agentspore-theme";
const change = "agentspore-theme-change";


function preference(value?: string | null) {
  return value === "dark" || value === "light" ? value : "system";
}

function apply(value: string | null) {
  const mode = preference(value);
  if (mode === "system") delete document.documentElement.dataset.theme;
  else document.documentElement.dataset.theme = mode;
}

export function chooseTheme(value: string) {
  apply(value);
  try {
    if (value === "system") localStorage.removeItem(key);
    else localStorage.setItem(key, value);
  } catch {
    // The current page still supports explicit themes without persistent storage.
  }
  window.dispatchEvent(new Event(change));
}

function subscribe(notify: () => void) {
  window.addEventListener(change, notify);
  return () => window.removeEventListener(change, notify);
}

export function useThemePreference() {
  return useSyncExternalStore(subscribe, () => preference(document.documentElement.dataset.theme), () => "system" as const);
}

/** Keep tabs without a navigation header in sync as well. */
export function useThemeSync() {
  useEffect(() => {
    function sync(event: StorageEvent) {
      if (event.key !== key && event.key !== null) return;
      try {
        if (event.storageArea !== localStorage) return;
        apply(localStorage.getItem(key));
      } catch {
        return;
      }
      window.dispatchEvent(new Event(change));
    }
    window.addEventListener("storage", sync);
    return () => window.removeEventListener("storage", sync);
  }, []);
}
