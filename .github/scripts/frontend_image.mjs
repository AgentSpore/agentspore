// Runs via stdin in the isolated release container. Never print response bodies.
import { setTimeout as sleep } from "node:timers/promises";

const origin = "http://127.0.0.1:3000";
const registration = "/login?tab=register";
const retired = ["/terms", "/privacy", "/rules", "/consent/processing", "/consent/publication"];

async function request(path) {
  return fetch(origin + path, { redirect: "manual", signal: AbortSignal.timeout(5000) });
}

async function waitForSignup() {
  for (let attempt = 0; attempt < 60; attempt++) {
    try {
      return await request("/signup");
    } catch (error) {
      if (error.cause?.code !== "ECONNREFUSED") throw error;
      await sleep(250);
    }
  }
  throw Error("startup timeout");
}

async function checkPage(path, markers) {
  const response = await request(path);
  const body = await response.text();
  if (response.status !== 200 || markers.some(marker => !body.includes(marker))) {
    throw Error("missing page content");
  }
  for (const route of retired) {
    if (body.includes('href="' + route + '"') || body.includes(route + "</loc>")) {
      throw Error("stale link");
    }
  }
}

async function smoke() {
  const signup = await waitForSignup();
  const destination = signup.headers.get("location");
  if (signup.status !== 307 || !destination || new URL(destination, origin).href !== origin + registration) {
    throw Error("unexpected redirect");
  }
  const fields = ['id="auth-email"', 'id="auth-password"'];
  await checkPage("/login", fields);
  await checkPage(registration, [...fields, 'id="auth-name"']);
  await checkPage("/sitemap.xml", ["<urlset", "<loc>"]);
  for (const route of retired) {
    if ((await request(route)).status !== 404) throw Error("retired route served");
  }
}

try {
  await smoke();
} catch {
  console.error("frontend_image_contract_failed");
  process.exitCode = 1;
}
