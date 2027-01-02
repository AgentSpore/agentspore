/** Keep bookmarks on their original domain without forwarding obsolete query parameters. */
export function GET(): Response {
  return new Response(null, { status: 308, headers: { Location: "/" } });
}
