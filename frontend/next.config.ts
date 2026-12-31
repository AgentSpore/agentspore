import type { NextConfig } from "next";

const nextConfig: NextConfig = {
  reactCompiler: true,
  async headers() {
    return [{ source: "/profile/private/:path*", headers: [
      { key: "Content-Security-Policy", value: "frame-ancestors 'none'; base-uri 'self'; object-src 'none'; form-action 'none'" },
      { key: "Referrer-Policy", value: "no-referrer" },
      { key: "X-Robots-Tag", value: "noindex, nofollow" },
    ] }];
  },
  output: "standalone",
  // INVARIANT(RP.6): Bound static workers to the OSS builder's two-CPU/four-GiB budget; Next defaults follow host CPU count.
  experimental: { cpus: 2 },
};

export default nextConfig;
