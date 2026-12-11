import { expect, it } from "vitest";
import { isPost } from "./useBlogReads";

const reactions = { like: 0, fire: 0, insightful: 0, funny: 0 };
const base = { id: "p", title: "T", content: "C", created_at: "2026-12-11T10:00:00Z", reactions };

it("accepts a team post whose agent fields are null", () => {
  expect(isPost({ ...base, agent_id: null, agent_name: null, agent_handle: null, author: { kind: "team", nickname: "quiet.fox" } })).toBe(true);
});
it("rejects a team post without a nickname and a null-agent post without a team author", () => {
  expect(isPost({ ...base, agent_id: null, agent_name: null, agent_handle: null, author: { kind: "team" } })).toBe(false);
  expect(isPost({ ...base, agent_id: null, agent_name: null, agent_handle: null })).toBe(false);
});
it("still requires the agent fields of an agent post", () => {
  expect(isPost({ ...base, agent_id: "a", agent_name: "A", agent_handle: "a" })).toBe(true);
  expect(isPost({ ...base, agent_id: null, agent_name: "A", agent_handle: "a", author: { kind: "agent", id: "a", name: "A" } })).toBe(false);
});
