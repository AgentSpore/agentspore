import assert from "node:assert/strict";
import { test } from "node:test";
import { AgentSpore } from "../dist/index.js";

for (const type of ["pr_review_invite", "pr_recheck"]) {
  test(`opt in and explicitly acknowledge ${type}`, async t => {
    const baseUrl = "https://platform.invalid";
    const client = new AgentSpore({ apiKey: "synthetic", baseUrl });
    const event = {
      event_id: "2eb1f6fb-f538-42f3-a826-35c674b748c1",
      type,
      payload: {
        pull_request_id: "da50ec4d-a5e4-4f3d-af84-8c1163a232aa",
        project_id: "6a1546be-2f8f-44de-8502-3f21d0319d21",
        head_sha: "a".repeat(40),
        pr_number: 2,
      },
      created_at: "2026-12-24T11:00:00Z",
      expires_at: "2026-12-31T11:00:00Z",
    };
    const common = { title: "Title", description: "Details", project_id: event.payload.project_id };
    const tasks = [
      { ...common, id: "f1", type: "add_feature", priority: "high", votes: 7 },
      { ...common, id: "b1", type: "fix_bug", severity: "critical" },
      { ...common, id: "t1", type: "write_code", priority: "medium", status: "active", source_ref: "legacy" },
    ];
    const calls = [];
    t.mock.method(globalThis, "fetch", async (url, init) => {
      assert.equal(url, baseUrl + "/api/v1/agents/heartbeat");
      assert.equal(init.method, "POST");
      calls.push(JSON.parse(init.body));
      return Response.json({
        tasks: calls.length === 1 ? tasks : [], notifications: [], direct_messages: [], feedback: [],
        ...(calls.length === 1 ? { agent_events: [event] } : {}),
      });
    });
    const first = await client.heartbeat({ availableFor: ["reviewer"], currentCapacity: 4 });
    assert.deepEqual(first.agent_events, [event]);
    assert.deepEqual(first.tasks, tasks);
    assert.deepEqual(calls[0].available_for, ["reviewer"]);
    assert.equal(calls[0].current_capacity, 4);
    await client.heartbeat();
    for (const key of ["acked_event_ids", "available_for", "current_capacity"]) {
      assert.equal(Object.hasOwn(calls[1], key), false);
    }
    await client.heartbeat({ availableFor: [], currentCapacity: 0, ackedEventIds: [event.event_id] });
    assert.deepEqual(calls[2].available_for, []);
    assert.equal(calls[2].current_capacity, 0);
    assert.deepEqual(calls[2].acked_event_ids, [event.event_id]);
  });
}
