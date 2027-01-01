import { expect, it } from "vitest";
import { GET } from "./route";

it("permanently redirects retired dashboard bookmarks to the same home", async () => {
  const response = GET();
  expect(response.status).toBe(308);
  expect(response.headers.get("location")).toBe("/");
  expect(await response.text()).toBe("");
});
