import { describe, expect, it } from "vitest";
import { emptyHighlights, findStampSpot, removeSpecks } from "./checks";
import type { Rgba } from "./raster";

function blank(w: number, h: number): Rgba {
  return { w, h, data: new Uint8ClampedArray(w * h * 4).fill(255) };
}

function ink(img: Rgba, x0: number, y0: number, x1: number, y1: number, v = 0) {
  for (let y = y0; y < y1; y++)
    for (let x = x0; x < x1; x++) {
      const j = (y * img.w + x) * 4;
      img.data[j] = img.data[j + 1] = img.data[j + 2] = v;
    }
}

const isInk = (img: Rgba, x: number, y: number) => img.data[(y * img.w + x) * 4] < 160;

describe("removeSpecks", () => {
  it("removes an isolated dot", () => {
    const img = blank(300, 300);
    ink(img, 150, 150, 155, 155);
    expect(isInk(removeSpecks(img), 152, 152)).toBe(false);
  });

  it("keeps a dot that sits near other ink", () => {
    const img = blank(300, 300);
    ink(img, 150, 150, 155, 155);
    ink(img, 100, 175, 250, 180); // stroke 20 px away
    expect(isInk(removeSpecks(img), 152, 152)).toBe(true);
  });
});

describe("emptyHighlights", () => {
  const w = 800, h = 600;
  const bar = { x0: 100, y0: 300, x1: 500, y1: 325 };
  function maskWithBar() {
    const m = new Uint8Array(w * h);
    for (let y = bar.y0; y < bar.y1; y++) for (let x = bar.x0; x < bar.x1; x++) m[y * w + x] = 1;
    return m;
  }

  it("flags a highlighted spot with nothing written", () => {
    const boxes = emptyHighlights(blank(w, h), maskWithBar());
    expect(boxes).toHaveLength(1);
    expect(boxes[0]).toMatchObject({ x: bar.x0, y: bar.y0, w: bar.x1 - bar.x0, h: bar.y1 - bar.y0 });
  });

  it("does not flag a spot with handwriting just above it", () => {
    const img = blank(w, h);
    ink(img, 150, 270, 400, 278); // stroke ~30 px above the bar
    ink(img, 160, 250, 168, 295); // and a tall letter
    expect(emptyHighlights(img, maskWithBar())).toHaveLength(0);
  });

  it("still flags a spot whose only ink is a printed label below it", () => {
    const img = blank(w, h);
    ink(img, 120, 350, 400, 362);
    expect(emptyHighlights(img, maskWithBar())).toHaveLength(1);
  });

  it("returns nothing when there is no highlighter", () => {
    expect(emptyHighlights(blank(w, h), new Uint8Array(w * h))).toEqual([]);
  });
});

describe("findStampSpot", () => {
  it("places the stamp in the blank lower half, inside the margins", () => {
    const img = blank(2550, 3300);
    ink(img, 0, 0, 2550, 1650, 30);
    const spot = findStampSpot(img, 3);
    expect(spot).not.toBeNull();
    expect(spot!.page).toBe(3);
    expect(spot!.width).toBe(220);
    expect(spot!.height).toBe(68);
    // PDF points, y from top: lower half of a 792 pt page, inside a ~9.6 pt margin.
    expect(spot!.y).toBeGreaterThan(396);
    expect(spot!.x).toBeGreaterThanOrEqual(9);
    expect(spot!.x + spot!.width).toBeLessThanOrEqual(612 - 9);
    expect(spot!.y + spot!.height).toBeLessThanOrEqual(792 - 9);
  });

  it("returns null when the page has no blank area big enough", () => {
    const img = blank(2550, 3300);
    for (let y = 0; y < 3300; y += 200) ink(img, 0, y, 2550, y + 4, 30);
    expect(findStampSpot(img, 1)).toBeNull();
  });
});
