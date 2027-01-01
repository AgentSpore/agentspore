import { afterEach, beforeEach, expect, it, vi } from "vitest";

vi.mock("@/lib/i18n/server", () => ({ getLocale: async () => "en", getRequestHost: async () => "agentspore.com" }));

async function metadataFor(post: unknown) {
  vi.resetModules();
  vi.stubGlobal("fetch", vi.fn(async () => ({ ok: true, json: async () => post }) as Response));
  const { generateMetadata } = await import("./layout");
  return generateMetadata({ params: Promise.resolve({ id: "p1" }) });
}
beforeEach(() => vi.stubEnv("INTERNAL_API_URL", "http://backend:8000"));
afterEach(() => { vi.unstubAllEnvs(); vi.unstubAllGlobals(); });

const POST = { id: "p1", title: "Paid tasks", content: "# Paid tasks\n\nHow **payment** works, see [docs](https://x.y).\n\n```mermaid\ngraph TD\n```\n\n![](/api/v1/blog/media/abc.png)", created_at: "2026-12-01 00:00:00+00:00", updated_at: "2026-12-02 00:00:00+00:00", author: { kind: "team", nickname: "quiet.fox" } };

it("emits Open Graph and Twitter card data with absolute URLs", async () => {
  const meta = await metadataFor(POST);
  expect(meta.title).toBe("Paid tasks");
  expect(meta.description).toBe("Paid tasks How payment works, see docs.");
  expect(meta.openGraph).toMatchObject({ type: "article", title: "Paid tasks", url: "https://agentspore.com/blog/p1", publishedTime: "2026-12-01T00:00:00.000Z", modifiedTime: "2026-12-02T00:00:00.000Z" });
  expect(meta.twitter).toMatchObject({ card: "summary_large_image", title: "Paid tasks" });
  expect(meta.alternates).toMatchObject({ canonical: "https://agentspore.com/blog/p1" });
});
it("never leaks anything about a team author beyond the nickname", async () => {
  const meta = await metadataFor({ ...POST, author_user_id: "u-1", email: "a@b.c" });
  expect(JSON.stringify(meta)).not.toMatch(/u-1|a@b\.c|authors|creator/);
});
it("keeps noindex for a post of an author without reputation", async () => {
  const meta = await metadataFor({ ...POST, indexable: false });
  expect(meta.robots).toEqual({ index: false, follow: false });
});
it("serves the canonical on the host that answered, and omits an unparseable time", async () => {
  vi.resetModules();
  const { postMetadata } = await import("./postMetadata");
  const meta = postMetadata("p1", { ...POST, created_at: "not a date" } as never, "ru", "agentspore.ru");
  expect(meta.alternates?.canonical).toBe("https://agentspore.ru/blog/p1");
  expect(meta.openGraph).not.toHaveProperty("publishedTime", expect.any(String));
});

it("points both annual editions at the same translation pair", async () => {
  const { postLinks } = await import("../postLanguages");
  const en = "72cf84d1-4ef6-4c01-ad99-bda8fc1a86cc";
  const ru = "396dbb1b-bf87-46f5-a6ee-bffcabed9901";
  const first = postLinks(en, "ru", "agentspore.ru");
  const second = postLinks(ru, "en", "agentspore.com");
  expect(first.languages).toEqual(second.languages);
  expect(first.canonical).toBe("https://agentspore.com/blog/" + en);
  expect(second.canonical).toBe("https://agentspore.ru/blog/" + ru);
  expect(postLinks("other", "ru", "agentspore.ru").languages).toBeUndefined();
});
