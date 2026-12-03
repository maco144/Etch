import { describe, expect, it } from "vitest";
import { resolveStamp } from "./stamp";

const spot = { page: 1, x: 300, y: 700, width: 220, height: 68 };

describe("resolveStamp", () => {
  it("uses the auto spot, on the real last page", () => {
    expect(resolveStamp({ lastKey: "b", lastSpot: spot, orientation: "portrait", pageCount: 3 })).toEqual({ ...spot, page: 3 });
  });

  it("defaults to the bottom margin of the last page when there is no auto spot", () => {
    const s = resolveStamp({ lastKey: "b", lastSpot: null, orientation: "portrait", pageCount: 2 })!;
    expect(s.page).toBe(2);
    expect(s.y + s.height).toBeLessThanOrEqual(792);
    expect(s.x).toBeCloseTo((612 - 220) / 2);
  });

  it("keeps a manual placement only while the same page is last", () => {
    const manual = { key: "a", rect: { x: 10, y: 20, width: 220, height: 68 } };
    expect(resolveStamp({ lastKey: "a", lastSpot: null, orientation: "portrait", pageCount: 1, manual })).toEqual({
      page: 1, x: 10, y: 20, width: 220, height: 68,
    });
    // A page was added (or the old last page deleted): the placement was for another page.
    const after = resolveStamp({ lastKey: "b", lastSpot: null, orientation: "portrait", pageCount: 2, manual })!;
    expect(after.page).toBe(2);
    expect(after.x).toBeCloseTo((612 - 220) / 2);
  });

  it("honours 'remove stamp' for the current last page only", () => {
    const removed = { key: "a", rect: null };
    expect(resolveStamp({ lastKey: "a", lastSpot: null, orientation: "portrait", pageCount: 1, manual: removed })).toBeNull();
    expect(resolveStamp({ lastKey: "b", lastSpot: null, orientation: "portrait", pageCount: 2, manual: removed })).not.toBeNull();
  });

  it("clamps a placement inside the page", () => {
    const manual = { key: "a", rect: { x: 700, y: 580, width: 220, height: 68 } }; // landscape-sized coords
    const s = resolveStamp({ lastKey: "a", lastSpot: null, orientation: "portrait", pageCount: 1, manual })!;
    expect(s.x + s.width).toBeLessThanOrEqual(612);
    expect(s.y + s.height).toBeLessThanOrEqual(792);
  });

  it("is null when there are no pages", () => {
    expect(resolveStamp({ lastKey: undefined, lastSpot: null, orientation: "portrait", pageCount: 0 })).toBeNull();
  });
});
