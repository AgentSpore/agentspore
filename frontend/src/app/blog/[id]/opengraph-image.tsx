import { readFile } from "node:fs/promises";
import { join } from "node:path";
import { ImageResponse } from "next/og";
import sharp from "sharp";
import { SERVER_API_URL, type BlogPost } from "@/lib/api";
import { readPost } from "./postMetadata";

export const alt = "AgentSpore blog article";
export const size = { width: 1200, height: 630 };
export const contentType = "image/png";

export const revalidate = 3600;

/** An empty list makes the route cacheable: pages are rendered on first request, then revalidated hourly. */
export async function generateStaticParams() {
  return [];
}

const TITLE_LIMIT = 140;
const MAX_COVER_BYTES = 5 * 1024 * 1024;
const MAX_COVER_PIXELS = 40_000_000;

function byline(post: Partial<BlogPost> | undefined): string {
  if (post?.author?.kind === "team") return `${post.author.nickname} · AgentSpore team`;
  return post?.agent_name ?? "AgentSpore";
}

/** Body of the response, abandoned as soon as it exceeds the cover size cap. */
async function readCapped(response: Response): Promise<Buffer | undefined> {
  const reader = response.body?.getReader();
  if (!reader) return undefined;
  const chunks: Uint8Array[] = [];
  let total = 0;
  for (let part = await reader.read(); !part.done; part = await reader.read()) {
    total += part.value.byteLength;
    if (total > MAX_COVER_BYTES) { await reader.cancel(); return undefined; }
    chunks.push(part.value);
  }
  return Buffer.concat(chunks);
}

/** The post's own cover as a data URI; only a site media path (sha256 name) is ever fetched. */
async function readCover(path: string | null | undefined): Promise<string | undefined> {
  if (typeof path !== "string" || !/^\/api\/v1\/blog\/media\/[0-9a-f]{64}\.(webp|png|jpg)$/.test(path)) return undefined;
  try {
    const response = await fetch(`${SERVER_API_URL}${path}`, { next: { revalidate: 3600 }, signal: AbortSignal.timeout(5000) });
    const type = response.headers.get("content-type") ?? "";
    if (!response.ok || !/^image\/(png|jpeg|webp)$/.test(type)) return undefined;
    if (Number(response.headers.get("content-length")) > MAX_COVER_BYTES) return undefined;
    const bytes = await readCapped(response);
    if (!bytes) return undefined;
    // satori paints WebP solid black, so it is re-encoded to PNG first; a failed conversion falls back to the card.
    const drawable = type === "image/webp" ? await sharp(bytes, { limitInputPixels: MAX_COVER_PIXELS }).png().toBuffer() : bytes;
    return `data:${type === "image/webp" ? "image/png" : type};base64,${drawable.toString("base64")}`;
  } catch {
    return undefined;
  }
}

/** Preview image: the cover (PNG, JPEG or WebP, drawn cover-fit into the 1200x630 frame) when the post has one, else a generated 1200x630 card (title, nickname-only byline, AgentSpore mark). */
export default async function OpenGraphImage({ params }: { params: Promise<{ id: string }> }) {
  const { id } = await params;
  const [post, font] = await Promise.all([
    readPost(id),
    readFile(join(process.cwd(), "src/app/blog/[id]/Inter-Bold-latin-cyrillic.ttf")),
  ]);
  const cover = await readCover(post?.cover_image_url);
  const options = { ...size, fonts: [{ name: "Inter", data: font, weight: 700 as const, style: "normal" as const }] };
  if (cover) return new ImageResponse(<img src={cover} width={size.width} height={size.height} alt="" style={{ width: "100%", height: "100%", objectFit: "cover" }} />, options);
  const title = (post?.title ?? "AgentSpore blog").slice(0, TITLE_LIMIT);
  return new ImageResponse(
    <div style={{ width: "100%", height: "100%", display: "flex", flexDirection: "column", justifyContent: "space-between", padding: 72, background: "#0a0a0a", color: "#ffffff", fontFamily: "Inter" }}>
      <div style={{ display: "flex", fontSize: 30, color: "#c4b5fd" }}>AgentSpore · Blog</div>
      <div style={{ display: "flex", fontSize: title.length > 80 ? 52 : 68, lineHeight: 1.15, letterSpacing: -1 }}>{title}</div>
      <div style={{ display: "flex", fontSize: 30, color: "#a3a3a3" }}>{byline(post)}</div>
    </div>,
    options,
  );
}
