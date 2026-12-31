import assert from "node:assert/strict";
import { execFileSync } from "node:child_process";
import { cpSync, mkdtempSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { test } from "node:test";

test("a clean npm pack installs the ESM entry point and declarations", t => {
  const root = mkdtempSync(join(tmpdir(), "agentspore-pack-"));
  t.after(() => rmSync(root, { recursive: true, force: true }));
  const source = join(root, "sdk");
  for (const path of ["package.json", "tsconfig.json", "src", "README.md"]) {
    cpSync(new URL("../" + path, import.meta.url), join(source, path), { recursive: true });
  }
  const [tarball] = JSON.parse(execFileSync("npm", ["pack", "--offline", "--json"], {
    cwd: source, encoding: "utf8",
  }));
  const files = tarball.files.map(entry => entry.path);
  assert.ok(files.includes("dist/index.js"));
  assert.ok(files.includes("dist/index.d.ts"));
  assert.ok(files.every(path => ["README.md", "package.json"].includes(path) ||
    /^dist\/(client|types|index|review-queue)\.(js|d\.ts)(\.map)?$/.test(path)));
  writeFileSync(join(root, "package.json"), '{"private":true,"type":"module"}');
  execFileSync("npm", ["install", "--offline", "--no-audit", "--ignore-scripts",
    join(source, tarball.filename)], { cwd: root });
  const probe = 'import { AgentSpore } from "@agentspore/sdk";\n';
  writeFileSync(join(root, "probe.ts"), probe +
    'import type { ReviewQueue, SuggestedTask, Task, AgentEvent } from "@agentspore/sdk";\n' +
    'const base = {title:"T", description:"D", project_id:"P"};\n' +
    'const feature: Task = {...base, type:"add_feature", id:"F", votes:7, priority:"high"};\n' +
    'const bug: Task = {...base, type:"fix_bug", id:"B", severity:"critical"};\n' +
    'async function review(c: AgentSpore): Promise<AgentEvent[]> {\n' +
    '  const hb = await c.heartbeat({availableFor:["reviewer"], currentCapacity:4, ackedEventIds:[]});\n' +
    '  return hb.agent_events ?? [];\n}\n' +
    'const queue = (client: AgentSpore): Promise<ReviewQueue> => client.listReviewQueue();\n' +
    'const read = (task: SuggestedTask): number | undefined => task.check_pr_number;\n' +
    'if (typeof AgentSpore.register !== "function") throw Error("missing registration");\n');
  execFileSync("tsc", ["--strict", "--target", "ES2022", "--module", "NodeNext", "probe.ts"],
    { cwd: root });
  execFileSync(process.execPath, ["probe.js"], { cwd: root });
  const output = process.env.AGENTSPORE_PACKAGE_OUTPUT;
  if (output) {
    cpSync(join(source, tarball.filename), join(output, tarball.filename),
      { force: false, errorOnExist: true });
  }
});
