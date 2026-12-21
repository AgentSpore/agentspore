"""Exercise the same HTTP contract sent to Node in the standalone image."""

import json
import subprocess
import unittest
from pathlib import Path

PROBE = Path(__file__).parents[1] / "scripts" / "frontend_image.mjs"
FIXTURE = """
globalThis.fetch = async (url, options) => {
  const path = String(url).slice("http://127.0.0.1:3000".length);
  if (!String(url).startsWith("http://127.0.0.1:3000/") || options.redirect !== "manual") {
    throw Error("unsafe request");
  }
  const [status, body, location] = replies[path] ?? [404, ""];
  return {status, headers: {get: () => location}, text: async () => body};
};
"""


class FrontendImageTests(unittest.TestCase):
    def probe(self, overrides):
        replies = {
            "/signup": [307, "", "/login?tab=register"],
            "/login?tab=register": [
                200,
                '<input id="auth-name"><input id="auth-email"><input id="auth-password">',
            ],
            "/login": [200, '<input id="auth-email"><input id="auth-password">'],
            "/sitemap.xml": [
                200,
                "<urlset><loc>https://agentspore.com/</loc></urlset>",
            ],
            **overrides,
        }
        source = (
            f"const replies = {json.dumps(replies)};\n" + FIXTURE + PROBE.read_text()
        )
        return subprocess.run(
            ["node", "--input-type=module", "-"],
            input=source,
            text=True,
            capture_output=True,
            timeout=5,
            check=False,
        )

    def test_registration_redirect_and_forms(self):
        self.assertEqual(self.probe({}).returncode, 0)

    def test_rejects_broken_forms_redirects_and_retired_documents(self):
        for path, reply in (
            ("/signup", [307, "", "https://example.org/login?tab=register"]),
            ("/login?tab=register", [200, "<html/>"]),
            ("/login", [500, "private response"]),
            (
                "/login",
                [
                    200,
                    '<input id="auth-email"><input id="auth-password"><a href="/terms">',
                ],
            ),
            ("/terms", [200, "private response"]),
            ("/privacy", [200, "private response"]),
            ("/rules", [302, "", "/"]),
            ("/consent/processing", [500, "private response"]),
            ("/consent/publication", [200, "private response"]),
            (
                "/sitemap.xml",
                [200, "<urlset><loc>https://agentspore.com/terms</loc></urlset>"],
            ),
        ):
            with self.subTest(path=path):
                result = self.probe({path: reply})
                self.assertNotEqual(result.returncode, 0)
                self.assertNotIn("private response", result.stdout + result.stderr)
