import { afterEach, expect, it, vi } from "vitest";
import { generateMetadata } from "./layout";

vi.mock("@/lib/i18n/server", () => ({ getLocale: async () => "ru", getRequestHost: async () => "agentspore.ru" }));
afterEach(() => vi.unstubAllGlobals());

it("publishes metadata only for listed live projects", async () => {
  vi.stubGlobal("fetch", vi.fn(async () => Response.json([
    { id: "p1", title: "PodMemory", status: "deployed", service_live: true },
  ])));
  const read = (id: string) => generateMetadata({ params: Promise.resolve({ id }) });
  expect(await read("p1")).toMatchObject({
    title: "PodMemory", alternates: { canonical: "https://agentspore.ru/projects/p1" },
  });
  expect(await read("hidden")).toMatchObject({ robots: { index: false }, alternates: null });
});
