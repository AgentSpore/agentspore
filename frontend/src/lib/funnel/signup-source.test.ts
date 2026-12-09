import { describe, expect, it } from "vitest";
import { captureSignupSource, readSignupSource, withSignupSource } from "./signup-source";

function memory() {
  const data = new Map<string, string>();
  return {
    getItem: (k: string) => data.get(k) ?? null,
    setItem: (k: string, v: string) => void data.set(k, v),
  };
}

describe("captureSignupSource", () => {
  it("stores the first touch and ignores a later visit with another ref", () => {
    const store = memory();
    captureSignupSource("?ref=moltbook", store);
    captureSignupSource("?ref=telegram", store);
    expect(readSignupSource(store)).toBe("moltbook");
  });

  it("falls back to utm_source, with ref winning when both are present", () => {
    const utm = memory();
    captureSignupSource("?utm_source=X", utm);
    expect(readSignupSource(utm)).toBe("x");
    const both = memory();
    captureSignupSource("?utm_source=x&ref=github", both);
    expect(readSignupSource(both)).toBe("github");
  });

  it("stores nothing without a channel and never a raw odd value", () => {
    const none = memory();
    captureSignupSource("?q=1", none);
    expect(readSignupSource(none)).toBeUndefined();
    const odd = memory();
    captureSignupSource("?ref=http://evil.example/a?b", odd);
    expect(readSignupSource(odd)).toBe("other");
  });

  it("does not throw when storage is unavailable", () => {
    const broken = { getItem: () => { throw new Error("denied"); }, setItem: () => { throw new Error("denied"); } };
    expect(() => captureSignupSource("?ref=x", broken)).not.toThrow();
    expect(readSignupSource(broken)).toBeUndefined();
  });
});

describe("withSignupSource", () => {
  it("appends ref to an existing query, starts one, or leaves it alone", () => {
    expect(withSignupSource("?consent=1&lang=en", "x")).toBe("?consent=1&lang=en&ref=x");
    expect(withSignupSource("", "x")).toBe("?ref=x");
    expect(withSignupSource("?consent=1", undefined)).toBe("?consent=1");
  });
});
