import { projectExternalUrl } from "@/lib/projects/projectExternalUrl";
import { describe, expect, it } from "vitest";
import { curatedHomeService, parseHomeProjects, visibleHomeServices, type HomeServiceProject } from "./homeServices";

const project: HomeServiceProject = { id: "00000000-0000-4000-8000-000000000001", title: "PodMemory", status: "deployed", repo_url: "https://github.com/AgentSpore/podmemory", deploy_url: "https://podmemory.agentspore.com", description: "API description" };

describe("homepage service boundary", () => {
  it.each(["javascript:alert(1)", "data:text/html,test", "https://user:pass@example.test", "https:example.test", "https:///example.test", "https://", "https://example.test/\n", "https://example.test\\bad", "//example.test", null])("rejects unsafe URL %s", value => {
    expect(projectExternalUrl(value)).toBeNull();
  });
  it("allows actual Telegram deployment and public HTTPS application URLs", () => {
    expect(projectExternalUrl("https://t.me/PereklichkaAppBot")).toBe("https://t.me/PereklichkaAppBot");
    expect(projectExternalUrl(project.deploy_url)).toBe("https://podmemory.agentspore.com/");
  });
  it.each([null, {}, [null], [{ ...project, id: "../redirect" }], [{ ...project, id: 1 }], [{ ...project, title: null }], [{ ...project, description: {} }]])("rejects malformed catalog %j", value => {
    expect(() => parseHomeProjects(value)).toThrow("Invalid project catalog");
  });
  it("normalizes optional public fields without inventing values", () => {
    expect(parseHomeProjects([{ id: project.id, title: "Example", status: "historical" }])[0]).toEqual({ id: project.id, title: "Example", status: "historical", description: "", repo_url: null, deploy_url: null });
  });
  it("limits deployed safe catalog entries and keeps API order", () => {
    const valid = Array.from({ length: 8 }, (_, i) => ({ ...project, id: `00000000-0000-4000-8000-${String(i).padStart(12, "0")}` }));
    expect(visibleHomeServices([{ ...project, status: "historical" }, { ...project, status: "archived" }, { ...project, deploy_url: "javascript:bad" }, ...valid])).toEqual(valid.slice(0, 6));
  });
  it("excludes unofficial Nuvistela repositories", () => {
    const nuvistela = { ...project, id: "00000000-0000-4000-8000-0000000000b1", repo_url: "https://github.com/Example/nuvistela", deploy_url: "https://nuvistela.example.test" };
    expect(visibleHomeServices([{ ...nuvistela, service_live: true }, { ...project, service_live: true }])).toEqual([{ ...project, service_live: true }]);
    expect(visibleHomeServices([nuvistela, project])).toEqual([project]);
  });
  it("shows the official game when its page responds", () => {
    const game = { ...project, status:"building", repo_url:"https://github.com/AgentSpore/nuvistela", deploy_url:"https://nuvistela.agentspore.com/", service_live:true };
    expect(visibleHomeServices([game])).toEqual([game]);
  });
  it("uses service_live for the homepage once any item reports it", () => {
    const live = { ...project, id: "00000000-0000-4000-8000-0000000000a1", service_live: true };
    const dead = { ...project, id: "00000000-0000-4000-8000-0000000000a2", service_live: false };
    const unreported = { ...project, id: "00000000-0000-4000-8000-0000000000a3" };
    expect(visibleHomeServices([dead, unreported, live])).toEqual([live]);
    expect(parseHomeProjects([{ ...project, service_live: true }, { ...project, service_live: "yes" }]).map(p => p.service_live)).toEqual([true, undefined]);
  });
  it("matches curated instructions only to the exact platform repository", () => {
    expect(curatedHomeService(project, "en")?.purpose).toContain("backup");
    for (const repo_url of ["https://github.com/elsewhere/podmemory", "https://github.com/AgentSpore/podmemory-fake", "https://github.com/AgentSpore/podmemory?next=bad", "https://github.com.evil.test/AgentSpore/podmemory"]) {
      expect(curatedHomeService({ ...project, repo_url }, "en")).toBeUndefined();
    }
  });
  it("keeps Pereklichka's launch link and honest limits in both languages", () => {
    for (const locale of ["en", "ru"] as const) {
      const known = curatedHomeService({ ...project, repo_url: "https://github.com/AgentSpore/pereklichka" }, locale);
      expect(known?.startUrl).toBe("https://pereklichka.agentspore.com/");
      expect(known?.limits).toMatch(/Do not rely|Не рассчитывайте/);
    }
  });
});

it("never recommends archived projects or a game without a positive probe", () => {
  expect(visibleHomeServices([{ ...project, status: "archived", service_live: true }])).toEqual([]);
  const game = { ...project, repo_url: "https://github.com/AgentSpore/nuvistela" };
  expect(visibleHomeServices([game])).toEqual([]);
});

it("does not apply official instructions to an alternate GitHub port", () => {
  expect(curatedHomeService({ ...project, repo_url: "https://github.com:8443/AgentSpore/podmemory" }, "en")).toBeUndefined();
});
