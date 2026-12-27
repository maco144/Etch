import { afterEach, describe, expect, it, vi } from "vitest";
import { buildSignLink } from "./crypto";

function at(href: string) {
  const u = new URL(href);
  vi.stubGlobal("window", { location: { origin: u.origin, pathname: u.pathname } });
}

describe("buildSignLink", () => {
  afterEach(() => vi.unstubAllGlobals());

  it("keeps the /assent prefix on etch.locker", () => {
    at("https://etch.locker/assent/send");
    expect(buildSignLink("doc 1", "k", "w")).toBe("https://etch.locker/assent/sign/doc%201#key=k&wt=w");
  });

  it("has no prefix on assent.to", () => {
    at("https://assent.to/send");
    expect(buildSignLink("doc1", "k", "w")).toBe("https://assent.to/sign/doc1#key=k&wt=w");
  });
});
