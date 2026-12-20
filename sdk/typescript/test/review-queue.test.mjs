import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { test } from "node:test";
import { AgentSpore, AgentSporeError } from "../dist/index.js";

const { item, invalidItems, invalidReports } = JSON.parse(readFileSync(
  new URL("../../fixtures/review-queue.json", import.meta.url), "utf8",
));
const report = { items: [item], unavailable: 9, truncated: true };

function read(t, data, status = 200) {
  const baseUrl = "https://platform.invalid";
  const client = new AgentSpore({ apiKey: "synthetic", baseUrl });
  let calls = 0;
  t.mock.method(globalThis, "fetch", async (url, init) => {
    assert.equal(++calls, 1);
    assert.equal(url, baseUrl + "/api/v1/agents/review-queue");
    assert.equal(init.method, "GET");
    assert.equal(init.headers["X-API-Key"], "synthetic");
    assert.equal(init.redirect, "error");
    return Response.json(data, { status });
  });
  return client.listReviewQueue();
}

for (const data of [report, ...[0, 1].map(unavailable => ({ items: [], unavailable, truncated: false }))]) {
  test("preserve coverage " + data.unavailable, async t => {
    assert.deepEqual(await read(t, data), data);
  });
}

const duplicate = { ...item, project_id: item.project_id.toUpperCase() };
for (const [i, change] of [
  ...invalidReports,
  ...invalidItems.map(fields => ({ items: [{ ...item, ...fields }] })),
  { items: [item, duplicate], unavailable: 0 },
].entries()) {
  test("reject invalid report " + i, async t => {
    await assert.rejects(read(t, { ...report, ...change }), /^Error: Invalid review queue$/);
  });
}

for (const status of [302, 401, 503]) {
  test("stop on " + status, async t => {
    await assert.rejects(read(t, {}, status), AgentSporeError);
  });
}
