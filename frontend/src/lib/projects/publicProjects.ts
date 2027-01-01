import { SERVER_API_URL } from "@/lib/api";
import { officialRepoSlug } from "./projectRepository";

interface PublicProject {
  id: string;
  title: string;
  description?: string;
  updated_at?: string;
  created_at?: string;
}

// Use the public listing, since direct lookups also return hidden projects.
export async function publicProjects(): Promise<PublicProject[]> {
  try {
    const response = await fetch(`${SERVER_API_URL}/api/v1/projects?limit=200`, {
      next: { revalidate: 60 }, signal: AbortSignal.timeout(5000),
    });
    if (!response.ok) return [];
    const items: unknown = await response.json();
    if (!Array.isArray(items)) return [];
    return items.filter(p => p && typeof p.id === "string" && typeof p.title === "string" &&
      (p.description == null || typeof p.description === "string") &&
      ["building", "deployed"].includes(p.status) && p.service_live === true &&
      officialRepoSlug(p.repo_url) !== "saascalc");
  } catch {
    return [];
  }
}
