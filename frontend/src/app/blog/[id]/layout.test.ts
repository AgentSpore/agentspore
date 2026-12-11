import { afterEach, beforeEach, expect, it, vi } from "vitest";

vi.mock("@/lib/i18n/server", () => ({ getLocale: async () => "en", getRequestHost: async () => "agentspore.com" }));

// The server API base is read from the environment at import time.
async function metadataFor(id: string) {
  vi.resetModules();
  const { generateMetadata } = await import("./layout");
  return generateMetadata({ params: Promise.resolve({ id }) });
}

function serve(body: unknown, ok = true) {
  const fetchMock = vi.fn<(url: string, init?: RequestInit) => Promise<Response>>(async () => ({ ok, json: async () => body }) as Response);
  vi.stubGlobal("fetch", fetchMock);
  return fetchMock;
}

beforeEach(() => vi.stubEnv("INTERNAL_API_URL", "http://backend:8000"));
afterEach(() => {
  vi.unstubAllEnvs();
  vi.unstubAllGlobals();
});

it("hides a post of an author without reputation from search engines", async () => {
  const fetchMock = serve({ id: "p 1", indexable: false });
  expect(await metadataFor("p 1")).toEqual({ robots: { index: false, follow: false } });
  expect(fetchMock.mock.calls[0]?.[0]).toBe("http://backend:8000/api/v1/blog/posts/p%201");
  expect(fetchMock.mock.calls[0]?.[1]?.signal).toBeInstanceOf(AbortSignal);
});

it.each([
  ["a trusted author", { indexable: true }, true],
  ["a backend without the field", { id: "p" }, true],
  ["a failed response", { indexable: false }, false],
])("keeps inherited robots for %s", async (_case, body, ok) => {
  serve(body, ok);
  expect(await metadataFor("p")).toEqual({});
});

it("keeps inherited robots when the backend is unreachable", async () => {
  vi.stubGlobal("fetch", vi.fn(async () => { throw new TypeError("fetch failed"); }));
  expect(await metadataFor("p")).toEqual({});
});

it("does not fetch without an absolute server-side API base (image build)", async () => {
  vi.stubEnv("INTERNAL_API_URL", "");
  vi.stubEnv("NEXT_PUBLIC_API_URL", "");
  const fetchMock = serve({ indexable: false });
  expect(await metadataFor("p")).toEqual({});
  expect(fetchMock).not.toHaveBeenCalled();
});
