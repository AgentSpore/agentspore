import { useEffect, useRef, useSyncExternalStore, type KeyboardEvent, type RefObject } from 'react';

const NARROW = '(max-width: 1023.98px)';

/** Arrow Up/Down move focus between the open buttons of the list. */
export function useListKeys(listRef: RefObject<HTMLDivElement | null>) {
  return (event: KeyboardEvent) => {
    if (event.key !== 'ArrowDown' && event.key !== 'ArrowUp') return;
    const buttons = [...(listRef.current?.querySelectorAll<HTMLElement>('[data-open]') ?? [])];
    const at = buttons.findIndex(button => button === document.activeElement);
    if (at < 0) return;
    event.preventDefault();
    buttons[Math.max(0, Math.min(buttons.length - 1, at + (event.key === 'ArrowDown' ? 1 : -1)))]?.focus();
  };
}

/** True from the given width up; the server snapshot is true so the markup without JavaScript shows everything. */
export function useMinWidth(px: number) {
  const query = `(min-width: ${px}px)`;
  return useSyncExternalStore(notify => {
    const list = window.matchMedia(query);
    list.addEventListener('change', notify);
    return () => list.removeEventListener('change', notify);
  }, () => window.matchMedia(query).matches, () => true);
}

/** True below the wide layout, where the panel is a full-screen sheet. */
export function useNarrowScreen() {
  return useSyncExternalStore(notify => {
    const query = window.matchMedia(NARROW);
    query.addEventListener('change', notify);
    return () => query.removeEventListener('change', notify);
  }, () => window.matchMedia(NARROW).matches, () => false);
}

/** Everything the sheet covers: siblings of the panel and of each ancestor up to `main`, then the siblings of `main` (the header). */
function coveredBy(panel: HTMLElement) {
  const covered: Element[] = [];
  let node: HTMLElement = panel;
  while (node.parentElement) {
    covered.push(...[...node.parentElement.children].filter(child => child !== node));
    if (node.id === 'main-content') break;
    node = node.parentElement;
  }
  return covered;
}

/** While the sheet is open: the page behind it is inert and does not scroll. */
export function useModalSheet(active: boolean, panelRef: RefObject<HTMLDivElement | null>) {
  useEffect(() => {
    const panel = panelRef.current;
    if (!active || !panel) return;
    const covered = coveredBy(panel), overflow = document.body.style.overflow;
    covered.forEach(element => element.setAttribute('inert', ''));
    document.body.style.overflow = 'hidden';
    return () => { covered.forEach(element => element.removeAttribute('inert')); document.body.style.overflow = overflow; };
  }, [active, panelRef]);
}

type PanelArgs = { detail: string | null; loading: boolean; setDetail: (id: string | null) => void; listRef: RefObject<HTMLDivElement | null> };

/** Focus moves into the panel when it opens, Escape closes it, and focus returns to the opener. */
export function useDetailPanel({ detail, loading, setDetail, listRef }: PanelArgs) {
  const panelRef = useRef<HTMLDivElement>(null), opener = useRef<string | null>(null);
  const open = (id: string) => { opener.current = id; setDetail(id); };
  const previous = useRef<string | null>(null);
  const close = () => setDetail(null);
  useEffect(() => {
    const was = previous.current;
    previous.current = detail;
    if (detail || !was) return;
    const id = opener.current ?? was;
    opener.current = null;
    (listRef.current?.querySelector<HTMLElement>(`[data-open="${id}"]`) ?? document.getElementById('main-content'))?.focus();
  }, [detail, listRef]);
  useEffect(() => {
    const panel = panelRef.current;
    if (!detail || loading || !panel) return;
    // Side panel starts below the intro: bring it under the sticky bars when it opened off screen.
    const { top } = panel.getBoundingClientRect();
    if (!window.matchMedia(NARROW).matches && (top < 100 || top > window.innerHeight - 200)) panel.scrollIntoView({ block: 'start', behavior: 'auto' });
    panel.querySelector<HTMLElement>('#panel-title')?.focus({ preventScroll: true });
  }, [detail, loading]);
  useEffect(() => {
    const onEscape = (event: globalThis.KeyboardEvent) => { if (event.key === 'Escape' && detail) close(); };
    document.addEventListener('keydown', onEscape);
    return () => document.removeEventListener('keydown', onEscape);
  });
  return { panelRef, open, close };
}
