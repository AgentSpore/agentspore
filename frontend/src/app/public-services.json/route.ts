import { readPublicServices } from "@/lib/publicServices.server";

export const dynamic = "force-dynamic";

export async function GET() {
  return Response.json(await readPublicServices(), {
    headers: { "Cache-Control": "no-store", "X-Robots-Tag": "noindex" },
  });
}
