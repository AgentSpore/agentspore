import { fileURLToPath } from "node:url";
import { defineConfig } from "vitest/config";

export default defineConfig({
  test: {
    // Let jsdom provide per-window storage even when Node exposes its own globals.
    execArgv: ["--no-experimental-webstorage"],
    // Only unit tests under src/. The Playwright suites in tests/ and e2e/ are
    // also *.spec.ts and must stay with their own runner.
    include: ["src/**/*.test.{ts,tsx}"],
  },
  resolve: {
    alias: { "@": fileURLToPath(new URL("./src", import.meta.url)) },
  },
});
