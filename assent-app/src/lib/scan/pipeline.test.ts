import { describe, expect, it } from "vitest";
import type { Quad } from "./geometry";
import type { Rgba } from "./raster";
import { processPage } from "./pipeline";
import { decodePhoto, ScanError } from "./client";

const quad: Quad = [
  { x: 180, y: 140 },
  { x: 1040, y: 215 },
  { x: 960, y: 1460 },
  { x: 110, y: 1385 },
];

/** Grey desk, off-white tilted page, a dark ink blob at the page's centre. */
function photo(): Rgba {
  const w = 1200, h = 1600;
  const data = new Uint8ClampedArray(w * h * 4);
  const inside = (x: number, y: number) => {
    for (let i = 0; i < 4; i++) {
      const a = quad[i], b = quad[(i + 1) % 4];
      if ((b.x - a.x) * (y - a.y) - (b.y - a.y) * (x - a.x) < 0) return false;
    }
    return true;
  };
  const cx = (quad[0].x + quad[1].x + quad[2].x + quad[3].x) / 4;
  const cy = (quad[0].y + quad[1].y + quad[2].y + quad[3].y) / 4;
  for (let y = 0; y < h; y++)
    for (let x = 0; x < w; x++) {
      let v = inside(x, y) ? 228 : 60;
      if (Math.hypot(x - cx, y - cy) < 40) v = 20;
      const j = (y * w + x) * 4;
      data[j] = data[j + 1] = data[j + 2] = v;
      data[j + 3] = 255;
    }
  return { w, h, data };
}

const lumAt = (img: Rgba, x: number, y: number) => {
  const j = (y * img.w + x) * 4;
  return 0.299 * img.data[j] + 0.587 * img.data[j + 1] + 0.114 * img.data[j + 2];
};

describe("processPage", () => {
  it("produces a clean Letter page with white corners and the ink kept", () => {
    const res = processPage(photo(), quad, 0);
    expect(res.orientation).toBe("portrait");
    expect([res.page.w, res.page.h]).toEqual([2550, 3300]);
    for (const [x, y] of [[5, 5], [2544, 5], [5, 3294], [2544, 3294]]) expect(lumAt(res.page, x, y)).toBe(255);
    let darkest = 255;
    for (let y = 1550; y < 1750; y += 4) for (let x = 1175; x < 1375; x += 4) darkest = Math.min(darkest, lumAt(res.page, x, y));
    expect(darkest).toBeLessThan(80);
    expect(res.emptyHighlights).toEqual([]);
    expect(res.stampSpot).not.toBeNull();
  }, 30_000);

  it("a quarter turn gives a landscape page", () => {
    const res = processPage(photo(), quad, 1);
    expect(res.orientation).toBe("landscape");
    expect([res.page.w, res.page.h]).toEqual([3300, 2550]);
  }, 30_000);
});

describe("decodePhoto", () => {
  it("reports an unreadable file as ScanError('unreadable')", async () => {
    const bad = new File([new Uint8Array([1, 2, 3])], "x.heic", { type: "image/heic" });
    const err = await decodePhoto(bad).catch((e) => e);
    expect(err).toBeInstanceOf(ScanError);
    expect(err.code).toBe("unreadable");
  });
});
