import { describe, expect, it } from "vitest";
import type { Project } from "@/lib/api";
import { CURATED_SERVICES } from "./curatedServices";
import { repoSlug } from "@/lib/projects/projectRepository";
import { splitServices } from "./serviceSections";

const project = (slug: string, over: Record<string, unknown> = {}) =>
  ({ id: slug, title: slug, status: "building", repo_url: `https://github.com/Example/${slug}`, ...over }) as unknown as Project;
const slugs = (items: readonly Project[]) => items.map(item => repoSlug(item.repo_url));
const curated = CURATED_SERVICES.en;

describe("splitServices excludes unrelated Nuvistela repositories", () => {
  it("keeps a non-live Nuvistela out of the archive while another project is archived", () => {
    const { archive } = splitServices([project("nuvistela", { service_live: false }), project("oldtool", { service_live: false })], curated);
    expect(slugs(archive)).toContain("oldtool");
    expect(slugs(archive)).not.toContain("nuvistela");
  });

  it("keeps a live Nuvistela out of every section", () => {
    const sections = splitServices([project("nuvistela", { service_live: true }), project("freshtool", { service_live: true, deploy_url: "https://fresh.example.test/" })], curated);
    expect(slugs(sections.liveOther)).toContain("freshtool");
    expect(slugs(sections.liveOther)).not.toContain("nuvistela");
    expect(sections.liveCurated.map(service => service.id)).not.toContain("nuvistela");
    expect(slugs(sections.archive)).not.toContain("nuvistela");
  });

  it("keeps Nuvistela out of the archive during the rollout fallback", () => {
    const { archive } = splitServices([project("nuvistela"), project("oldtool")], curated);
    expect(slugs(archive)).toContain("oldtool");
    expect(slugs(archive)).not.toContain("nuvistela");
  });
});

describe("official Nuvistela availability", () => {
  const game = project("nuvistela", { repo_url: "https://github.com/AgentSpore/nuvistela", deploy_url: "https://nuvistela.agentspore.com/" });
  it("lists only the verified game and discloses limited generation in both locales", () => {
    for (const services of [CURATED_SERVICES.en, CURATED_SERVICES.ru]) {
      const live = splitServices([{ ...game, service_live: true }], services);
      expect(live.liveCurated.map(s => s.id)).toEqual(["nuvistela"]);
      expect(live.liveCurated[0].limits).toContain("OpenRouter");
      expect(live.liveCurated[0].checked).toMatch(/19 (December|декабря) 2026/);
      expect(live.liveCurated[0].start).toMatch(/Try.*example|Попробовать пример/i);
      expect(live.liveOther).toHaveLength(0);
      expect(live.archive).toHaveLength(0);
      expect(splitServices([{ ...game, service_live: false }], services).archive).toEqual([{ ...game, service_live: false }]);
      expect(splitServices([game], services).liveCurated.map(s => s.id)).not.toContain("nuvistela");
    }
  });
});

it("keeps an archived official service out of legacy recommendations", () => {
  const archived = project("podmemory", { status: "archived", repo_url: "https://github.com/AgentSpore/PodMemory/" });
  const result = splitServices([archived], curated);
  expect(result.liveCurated.map(service => service.id)).not.toContain("podmemory");
  expect(result.archive).toEqual([archived]);
});

it("keeps a historical project with a positive probe in the official selection", () => {
  const pod = project("podmemory", { status: "historical", service_live: true, repo_url: "https://github.com/AgentSpore/PodMemory/" });
  expect(splitServices([pod], curated).liveCurated.map(service => service.id)).toEqual(["podmemory"]);
});

it("hides retired SaaSCalc even with a stale positive probe", () => {
  const calc = project("saascalc", { status: "historical", service_live: true, repo_url: "https://github.com/AgentSpore/SaaSCalc/" });
  expect(splitServices([calc], curated)).toEqual(splitServices([], curated));
});

it("keeps a seventh live service in the initial showcase selection", () => {
  const others = Array.from({ length: 6 }, (_, index) =>
    project("other" + index, { service_live: true, deploy_url: "https://example.test/" }));
  const seventh = project("podmemory", { repo_url: "https://github.com/AgentSpore/podmemory", service_live: true });
  for (const services of Object.values(CURATED_SERVICES)) {
    const selection = splitServices([...others, seventh], services);
    expect(selection.liveCurated.map(item => item.id)).toEqual(["podmemory"]);
    expect(selection.liveOther).toHaveLength(6);
  }
});
