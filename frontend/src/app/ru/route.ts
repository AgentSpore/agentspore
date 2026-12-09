import { LOCALE_COOKIE } from "@/lib/i18n/locale";

/** Shared links to `/ru` land on the home page in Russian, using the same cookie as the language switch. */
export async function GET(request: Request) {
  const secure = new URL(request.url).protocol === "https:" || request.headers.get("x-forwarded-proto") === "https" ? "; Secure" : "";
  return new Response(null, {
    status: 307,
    headers: { Location: "/", "Set-Cookie": `${LOCALE_COOKIE}=ru; Path=/; Max-Age=31536000; SameSite=Lax${secure}` },
  });
}
