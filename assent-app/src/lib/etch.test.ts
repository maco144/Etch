import { describe, expect, it } from "vitest";
import { looksLikeCompleteEmail } from "./etch";

describe("looksLikeCompleteEmail", () => {
  it("waits for an @ with a dot after it", () => {
    for (const partial of ["", "a", "ann", "ann@", "ann@example", "ann@example.", "@example.com", "ann.lee", "  "]) {
      expect(looksLikeCompleteEmail(partial), partial).toBe(false);
    }
  });

  it("accepts finished addresses", () => {
    for (const done of ["ann@example.com", "ann.lee@mail.example.org", " ann@x.io "]) {
      expect(looksLikeCompleteEmail(done), done).toBe(true);
    }
  });
});
