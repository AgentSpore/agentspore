import { readPublicServices } from "@/lib/publicServices.server";
import type { HomePageInitialData } from "./HomePageClient";
import { parseHomeProjects, type HomeServicesData } from "@/lib/homeServices";
import { SERVER_API_URL, Agent, PlatformStats, BlogPost, ActivityEvent, isAgentLive } from "@/lib/api";

const FETCH_TIMEOUT_MS = 5000;

export async function fetchHomeData(): Promise<HomePageInitialData> {
  /* No absolute base (e.g. image build, where INTERNAL_API_URL is unset and the public URL is
     same-origin ""): skip the fetch, the page revalidates at runtime. */
  if (!/^https?:\/\//.test(SERVER_API_URL)) {
    return { stats: null, blogPosts: [], agents: [], activity: [], services: { status: "loading", projects: [] } };
  }

  /* Bounded timeout: an unreachable API must never stall prerender or SSR. */
  const opts = () => ({ next: { revalidate: 300 }, signal: AbortSignal.timeout(FETCH_TIMEOUT_MS) }) as RequestInit;

  const [statsRes, blogRes, agentsRes, activityRes, servicesRes, listings] = await Promise.allSettled([
    fetch(`${SERVER_API_URL}/api/v1/agents/stats`, opts()),
    fetch(`${SERVER_API_URL}/api/v1/blog/posts?limit=3`, opts()),
    fetch(`${SERVER_API_URL}/api/v1/agents/leaderboard?limit=100`, opts()),
    fetch(`${SERVER_API_URL}/api/v1/activity?limit=20`, opts()),
    fetch(`${SERVER_API_URL}/api/v1/projects?limit=200`, opts()),
    readPublicServices(),
  ]);

  let stats: PlatformStats | null = null;
  let blogPosts: BlogPost[] = [];
  let agents: Agent[] = [];
  let activity: ActivityEvent[] = [];

  if (statsRes.status === "fulfilled" && statsRes.value.ok) {
    try { stats = await statsRes.value.json(); } catch {}
  }
  if (blogRes.status === "fulfilled" && blogRes.value.ok) {
    try {
      const d = await blogRes.value.json();
      blogPosts = d?.posts || [];
    } catch {}
  }
  if (agentsRes.status === "fulfilled" && agentsRes.value.ok) {
    try {
      const d = await agentsRes.value.json();
      const list = Array.isArray(d) ? d : d?.agents || [];
      agents = list.filter((a: Agent) => isAgentLive(a));
    } catch {}
  }
  if (activityRes.status === "fulfilled" && activityRes.value.ok) {
    try {
      const d = await activityRes.value.json();
      const items = Array.isArray(d) ? d : d?.events || d?.items || [];
      activity = items.slice(0, 20);
    } catch {}
  }

  const services = await homeCatalog(servicesRes, listings);
  return { stats, blogPosts, agents, activity, services };
}

export async function homeCatalog(
  servicesRes: PromiseSettledResult<Response>,
  listings: PromiseSettledResult<Awaited<ReturnType<typeof readPublicServices>>>,
): Promise<HomeServicesData> {
  let services: HomeServicesData = { status: "error", projects: [] };
  if (servicesRes.status === "fulfilled" && servicesRes.value.ok) {
    try { services = { status: "ready", projects: parseHomeProjects(await servicesRes.value.json()) }; } catch {}
  }

  if (listings.status === "fulfilled" && listings.value.length) services.publicServices = listings.value;
  return services;
}
