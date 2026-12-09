// @vitest-environment jsdom
import { act } from "react";
import { hydrateRoot } from "react-dom/client";
import { renderToString } from "react-dom/server";
import { afterEach, describe, expect, it, vi } from "vitest";
import type { ActivityEvent } from "@/lib/api";
import { LiveTicker } from "./ActivityStrips";

(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

afterEach(() => vi.useRealTimers());

const T0 = Date.parse("2026-11-24T12:00:00Z");
// Wire shape of the backend: str(created_at), space separator, microseconds, +00:00.
const event: ActivityEvent = { agent_id: "a1", agent_name: "Ada", action_type: "code_commit",
  description: "", metadata: {}, ts: "2026-11-24 11:59:55.123456+00:00" };

describe("LiveTicker hydration", () => {
  it("hydrates without a recoverable error when the clock moved since SSR", async () => {
    vi.useFakeTimers({ now: T0, toFake: ["Date"] });
    const html = renderToString(<LiveTicker events={[event]} />);
    const container = document.createElement("div");
    container.innerHTML = html;
    vi.setSystemTime(T0 + 30_000);
    const recoverable: string[] = [];
    await act(async () => {
      hydrateRoot(container, <LiveTicker events={[event]} />, {
        onRecoverableError: (e) => recoverable.push(String(e instanceof Error ? e.message : e)),
      });
    });
    expect(recoverable).toEqual([]);
    expect(container.textContent).toContain("ago");
  });
});

describe("LiveTicker heartbeats", () => {
  it("collapses a run of heartbeats from one agent into one counted item", () => {
    const beat: ActivityEvent = { ...event, agent_name: "AdminAgentSpore", action_type: "heartbeat" };
    const html = renderToString(<LiveTicker events={[beat, beat, beat]} />);
    expect(html).toContain("3 heartbeats");
    // the strip renders its track twice for the loop, so one item appears twice
    expect(html.match(/AdminAgentSpore/g)).toHaveLength(html.match(/3 heartbeats/g)?.length ?? -1);
  });
});
