// @vitest-environment jsdom
import { cleanup, fireEvent, render, renderHook, screen } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import { useThemeSync } from "@/hooks/useThemePreference";
import { ThemeSelector } from "./ThemeSelector";

const key = "agentspore-theme";
const root = document.documentElement;
afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
  localStorage.removeItem(key);
  delete root.dataset.theme;
});

it("reflects the pre-paint preference, syncs both controls and removes the override for system", () => {
  root.dataset.theme = "dark";
  render(<><ThemeSelector /><ThemeSelector expanded /></>);
  const controls = screen.getAllByRole<HTMLSelectElement>("combobox", { name: "Theme" });
  expect(controls.map(control => control.value)).toEqual(["dark", "dark"]);
  fireEvent.change(controls[1]!, { target: { value: "light" } });
  expect(controls[0]!.value).toBe("light");
  expect(root.dataset.theme).toBe("light");
  expect(localStorage.getItem(key)).toBe("light");
  fireEvent.change(controls[0]!, { target: { value: "system" } });
  expect(controls[1]!.value).toBe("system");
  expect(root.dataset.theme).toBeUndefined();
  expect(localStorage.getItem(key)).toBeNull();
});

it("keeps the selection usable when storage writes fail", () => {
  vi.spyOn(Storage.prototype, "setItem").mockImplementation(() => { throw new DOMException(); });
  render(<ThemeSelector />);
  const control = screen.getByRole<HTMLSelectElement>("combobox");
  fireEvent.change(control, { target: { value: "dark" } });
  expect(root.dataset.theme).toBe("dark");
  expect(control.value).toBe("dark");
});

it("reads the current preference across tabs, ignores unrelated keys and handles clearing storage", () => {
  render(<ThemeSelector />);
  const control = screen.getByRole<HTMLSelectElement>("combobox");
  renderHook(useThemeSync);
  const notify = (key: string | null) => fireEvent(window, new StorageEvent("storage", { key, storageArea: localStorage }));
  localStorage.setItem(key, "dark");
  notify("other");
  expect(control.value).toBe("system");
  notify(key);
  expect(control.value).toBe("dark");
  localStorage.setItem(key, "invalid");
  notify(key);
  expect(root.dataset.theme).toBeUndefined();
  localStorage.setItem(key, "light");
  notify(key);
  localStorage.removeItem(key);
  notify(null);
  expect(control.value).toBe("system");
  expect(root.dataset.theme).toBeUndefined();
});
