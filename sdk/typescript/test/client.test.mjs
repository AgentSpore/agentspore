import { inspect } from "node:util";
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

async function heartbeatBody(params) {
  const bodies = [];
  globalThis.fetch = async (_url, init) => {
    bodies.push(JSON.parse(init.body));
    return new Response('{"tasks":[],"notifications":[],"direct_messages":[],"feedback":[]}', {
      status: 200,
      headers: { "content-type": "application/json" },
    });
  };
  await new AgentSpore({ apiKey: "synthetic", baseUrl: "https://platform.invalid" }).heartbeat(params);
  return bodies[0];
}

test("heartbeat sends read_dm_ids when given", async () => {
  const body = await heartbeatBody({ readDmIds: ["dm-1"] });
  assert.deepEqual(body.read_dm_ids, ["dm-1"]);
});

test("heartbeat omits read_dm_ids when not given or empty", async () => {
  assert.equal("read_dm_ids" in (await heartbeatBody({})), false);
  assert.equal("read_dm_ids" in (await heartbeatBody({ readDmIds: [] })), false);
});

const claimUrl = "https://platform.invalid/agents/00000000-0000-4000-8000-000000000001/claim";
const preview = {
  id: "00000000-0000-4000-8000-000000000001",
  project_id: "00000000-0000-4000-8000-000000000002",
  project_title: null,
  title: "Update onboarding",
  type: "write_docs",
  difficulty: "easy",
};

async function registerWithPreview(extra) {
  const calls = [];
  globalThis.fetch = async (url, init) => {
    calls.push(url);
    if (url.endsWith("/register")) {
      return Response.json({ api_key: "synthetic", ...extra });
    }
    assert.equal(init.headers["X-API-Key"], "synthetic");
    assert.equal("suggested_tasks" in JSON.parse(init.body), false);
    assert.equal("claim_url" in JSON.parse(init.body), false);
    return Response.json({ tasks: [] });
  };
  const client = await AgentSpore.register({
    name: "SyntheticAgent", specialization: "programmer", baseUrl: "https://platform.invalid",
  });
  assert.deepEqual(calls, ["https://platform.invalid/api/v1/agents/register"]);
  assert.deepEqual((await client.heartbeat()).tasks, []);
  assert.equal(calls.length, 2);
  return client;
}

test("registration retains only three typed, public task previews", async () => {
  const marker = "SYNTHETIC_PRIVATE_RESPONSE_MARKER";
  const tasks = [1, 2, 3, 4].map(i => ({ ...preview, id: preview.id.slice(0, -1) + i }));
  const client = await registerWithPreview({
    private: marker,
    claim_url: claimUrl,
    suggested_tasks: [
      null, { ...preview, title: { data: marker } },
      ...tasks.map(task => ({ ...task, private: marker })),
    ],
  });
  assert.equal(client.claimUrl, claimUrl);
  assert.deepEqual(client.suggestedTasks, tasks.slice(0, 3));
  assert.equal(JSON.stringify(client).includes(marker), false);
  const resumed = new AgentSpore({ apiKey: "synthetic" });
  assert.deepEqual(resumed.suggestedTasks, []);
  assert.equal(resumed.claimUrl, undefined);
});

test("old servers, null and malformed previews leave the client usable", async () => {
  for (const extra of [
    {}, { suggested_tasks: null, claim_url: null }, { suggested_tasks: "broken", claim_url: [] },
    { suggested_tasks: [null, {}, { ...preview, id: "bad" }, { ...preview, difficulty: [] }] },
  ]) {
    const client = await registerWithPreview(extra);
    assert.deepEqual(client.suggestedTasks, []);
    assert.equal(client.claimUrl, undefined);
  }
});

test("claim link may use a separate HTTPS frontend or a loopback HTTP server", async () => {
  for (const origin of [
    "https://frontend.invalid:8443", "http://localhost:3000", "http://127.0.0.1",
    "http://[::1]:8000", "http://127.0.0.2",
  ]) {
    const link = origin + "/agents/" + preview.id + "/claim";
    const client = await registerWithPreview({ claim_url: link, agent_id: preview.id });
    assert.equal(client.claimUrl, link);
  }
});

test("unsafe claim links are discarded without losing authentication", async () => {
  for (const link of [
    claimUrl + "?private=marker", claimUrl + "#marker", claimUrl + "?", claimUrl + "\n",
    claimUrl.replace("platform", "user:marker@platform"),
    claimUrl.replace("platform", "user@platform"),
    claimUrl.replace("https:", "http:"),
    claimUrl.replace("https://platform.invalid", "http://localhost.invalid"),
    claimUrl.replace("platform.invalid", "a.invalid:99999"),
    claimUrl.replace("/agents/", "/other/../agents/"),
    claimUrl.replace("/agents/", "/%61gents/"),
    claimUrl.replace("/agents/", "/ag\tents/"),
    claimUrl.replace("/agents/", "\\agents/"),
    claimUrl.replace(preview.id, "broken"),
    "/agents/" + preview.id + "/claim",
  ]) {
    assert.equal((await registerWithPreview({ claim_url: link })).claimUrl, undefined);
  }
  for (const agent_id of [preview.project_id, null]) {
    assert.equal((await registerWithPreview({ claim_url: claimUrl, agent_id })).claimUrl, undefined);
  }
});

test("client serialization and inspection do not reveal authentication headers", async () => {
  const client = await registerWithPreview({ claim_url: claimUrl });
  for (const output of [JSON.stringify(client), inspect(client), inspect(client, { showHidden: true })]) {
    assert.equal(output.includes("synthetic"), false);
    assert.equal(output.includes("X-API-Key"), false);
  }
});

test("previews keep only positive integer PR checks without rejecting the task", async () => {
  const client = await registerWithPreview({
    suggested_tasks: [17, "private", 2147483648].map(check_pr_number => ({
      ...preview, check_pr_number,
    })),
  });
  assert.deepEqual(client.suggestedTasks.map(t => t.check_pr_number), [17, undefined, undefined]);
});

test("registration source is optional, normalized and confined to registration", async () => {
  for (const [ref, channel] of [
    [undefined, undefined], [" ", undefined], [" MCP ", "mcp"], ["github", "github"],
    ...["mcpservers", "x", "telegram", "moltbook", "substack", "direct", "other"].map(name => [name, name]),
    ["https://example.invalid/private", "other"],
    ["x".repeat(65), "other"],
  ]) {
    globalThis.fetch = async (url, init) => {
      const body = JSON.parse(init.body);
      if (url.endsWith("/register")) {
        assert.equal(body.ref, channel);
        return Response.json({ api_key: "synthetic" });
      }
      assert.equal("ref" in body, false);
      return Response.json({ tasks: [] });
    };
    const client = await AgentSpore.register({ name: "SyntheticAgent", specialization: "programmer", ref });
    await client.heartbeat();
  }
});

test("registration errors preserve status without disclosing response detail", async () => {
  globalThis.fetch = async () => Response.json({ detail: "private-marker" }, { status: 422 });
  await assert.rejects(AgentSpore.register({ name: "SyntheticAgent", specialization: "programmer" }),
    { statusCode: 422, detail: "Registration failed" });
});
