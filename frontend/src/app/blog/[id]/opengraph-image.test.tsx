import { afterEach, beforeEach, expect, it, vi } from "vitest";

const POST = { id: "p1", title: "Платные задачи", author: { kind: "team", nickname: "quiet.fox" } };
const realFetch = globalThis.fetch;
async function render(post: object, media?: Response) {
  vi.resetModules();
  vi.stubGlobal("fetch", vi.fn(async (url: string | URL, init?: RequestInit) => {
    if (!String(url).startsWith("http://backend:8000")) return realFetch(url, init);
    return String(url).includes("/media/") ? (media ?? new Response("x", { status: 404 })) : Response.json(post);
  }));
  const { default: image } = await import("./opengraph-image");
  return image({ params: Promise.resolve({ id: "p1" }) });
}
beforeEach(() => vi.stubEnv("INTERNAL_API_URL", "http://backend:8000"));
afterEach(() => { vi.unstubAllEnvs(); vi.unstubAllGlobals(); });

it("serves the cover as the preview image when the post has one", async () => {
  const res = await render({ ...POST, cover_image_url: "/api/v1/blog/media/abc123.png" }, new Response(new Uint8Array([1, 2, 3]), { headers: { "content-type": "image/png" } }));
  expect(res.headers.get("content-type")).toBe("image/png");
  expect(new Uint8Array(await res.arrayBuffer())).toEqual(new Uint8Array([1, 2, 3]));
});
it("generates a PNG card for a post without a cover, and when the cover cannot be read", async () => {
  for (const body of [POST, { ...POST, cover_image_url: "/api/v1/blog/media/abc123.png" }]) {
    const res = await render(body);
    expect(res.headers.get("content-type")).toBe("image/png");
    expect(new Uint8Array(await res.arrayBuffer()).slice(1, 4)).toEqual(new TextEncoder().encode("PNG"));
  }
});
it("never fetches a cover outside the media path", async () => {
  await render({ ...POST, cover_image_url: "https://evil.example/x.png" });
  const urls = vi.mocked(fetch).mock.calls.map(([u]) => String(u));
  expect(urls.some((u) => u.includes("evil.example"))).toBe(false);
});
