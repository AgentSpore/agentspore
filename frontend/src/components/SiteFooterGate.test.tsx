// @vitest-environment jsdom
import { afterEach, expect, it, vi } from "vitest";
import { cleanup, render, screen } from "@testing-library/react";
import { SiteFooterGate } from "./SiteFooterGate";

const nav = vi.hoisted(() => ({ path: "/" }));
vi.mock("next/navigation", () => ({ usePathname: () => nav.path }));

vi.stubGlobal("ResizeObserver", class { observe() {} disconnect() {} });

afterEach(cleanup);

it.each([["/", true], ["/agents", true], ["/chat/extra", true], ["/chat", false], ["/agents/abc/chat", false], ["/agents/abc", true], ["/agents/abc/claim", true], ["/agents/chat", true]])("on %s footer shown=%s", (path, shown) => {
  nav.path = path;
  render(<SiteFooterGate><footer>foot</footer></SiteFooterGate>);
  expect(screen.queryByText("foot") !== null).toBe(shown);
});
