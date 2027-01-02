import { afterEach, expect, it, vi } from "vitest";

const url = "https://chekli.agentspore.com/";

afterEach(() => {
  vi.useRealTimers();
  vi.unstubAllGlobals();
  vi.resetModules();
});

it("probes only the approved public page once across simultaneous reads", async () => {
  const probe = vi.fn(async () => new Response(null, {
    headers: { "content-type": "text/html; charset=utf-8", "x-private": "never return" },
  }));
  vi.stubGlobal("fetch", probe);
  const { GET } = await import("./route");
  const results = await Promise.all([GET(), GET()]);
  expect(probe).toHaveBeenCalledTimes(1);
  expect(probe).toHaveBeenCalledWith(url, expect.objectContaining({
    method: "HEAD", redirect: "error", credentials: "omit", signal: expect.any(AbortSignal),
  }));
  for (const result of results) {
    expect(await result.json()).toEqual([{ slug: "chekli", url, live: true }]);
    expect(result.headers.get("x-private")).toBeNull();
  }
});

it("expires positive health and recovers after a failed probe", async () => {
  vi.useFakeTimers();
  const ok = () => new Response(null, { headers: { "content-type": "text/html" } });
  const probe = vi.fn().mockResolvedValueOnce(ok()).mockRejectedValueOnce(new Error("offline"))
    .mockResolvedValueOnce(new Response(null, { status: 503 }))
    .mockResolvedValueOnce(new Response(null, { headers: { "content-type": "application/json" } }))
    .mockResolvedValueOnce(ok());
  vi.stubGlobal("fetch", probe);
  const { GET } = await import("./route");
  for (const live of [true, false, false, false, true]) {
    expect(await (await GET()).json()).toEqual([{ slug: "chekli", url, live }]);
    expect(await (await GET()).json()).toEqual([{ slug: "chekli", url, live }]);
    vi.advanceTimersByTime(301_000);
  }
  expect(probe).toHaveBeenCalledTimes(5);
});
