import { afterEach, describe, expect, it, vi } from "vitest";
import { basePrefix, pathFor, verifyPath } from "./routing";

const at = (pathname: string) => vi.stubGlobal("window", { location: { pathname } });

afterEach(() => {
  vi.unstubAllGlobals();
});

describe("routing", () => {
  it("links under /assent on etch.locker", () => {
    at("/assent/sign");
    expect(basePrefix()).toBe("/assent");
    expect(pathFor("home")).toBe("/assent");
    expect(pathFor("sign")).toBe("/assent/sign");
    expect(pathFor("privacy")).toBe("/assent/privacy");
  });

  it("links from the root on assent.to", () => {
    at("/sign/abc");
    expect(basePrefix()).toBe("");
    expect(pathFor("home")).toBe("/");
    expect(pathFor("send")).toBe("/send");
    expect(pathFor("scan")).toBe("/scan");
  });

  it("keeps /verify the same on both hosts", () => {
    at("/assent");
    expect(verifyPath("rec-1")).toBe("/verify/rec-1");
    at("/");
    expect(verifyPath("rec-1")).toBe("/verify/rec-1");
  });
});
