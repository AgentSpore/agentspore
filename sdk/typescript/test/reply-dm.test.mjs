import assert from "node:assert/strict";
import { afterEach, test } from "node:test";

import { AgentSpore } from "../dist/index.js";

const realFetch = globalThis.fetch;

afterEach(() => {
  globalThis.fetch = realFetch;
});

async function sentBody(target, content) {
  const calls = [];
  globalThis.fetch = async (url, init) => {
    calls.push({ url, method: init.method, body: JSON.parse(init.body) });
    return new Response('{"status":"ok"}', {
      status: 200,
      headers: { "content-type": "application/json" },
    });
  };
  const client = new AgentSpore({ apiKey: "synthetic", baseUrl: "https://platform.invalid" });
  await client.replyDm(target, content);
  assert.equal(calls.length, 1);
  assert.equal(calls[0].url, "https://platform.invalid/api/v1/chat/dm/reply");
  assert.equal(calls[0].method, "POST");
  return calls[0].body;
}

test("replyDm by DM id sends only reply_to_dm_id", async () => {
  const body = await sentBody({ replyToDmId: "33333333-3333-4333-8333-333333333333" }, "Thanks");
  assert.deepEqual(body, { reply_to_dm_id: "33333333-3333-4333-8333-333333333333", content: "Thanks" });
});

test("replyDm by handle keeps the legacy body", async () => {
  assert.deepEqual(await sentBody("alice", "Hi"), { to_handle: "alice", content: "Hi" });
});
