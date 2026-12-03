import { describe, expect, it } from "vitest";
import { detectPageQuad, homography, orderQuad, pageSizeFor, rotateQuad, warp, type Pt, type Quad } from "./geometry";
import type { Rgba } from "./raster";

/** Dark background with a white convex quad (TL, TR, BR, BL) drawn on it. */
function photoWithPage(w: number, h: number, q: Quad): Rgba {
  const data = new Uint8ClampedArray(w * h * 4);
  const inside = (x: number, y: number) => {
    for (let i = 0; i < 4; i++) {
      const a = q[i], b = q[(i + 1) % 4];
      if ((b.x - a.x) * (y - a.y) - (b.y - a.y) * (x - a.x) < 0) return false;
    }
    return true;
  };
  for (let y = 0; y < h; y++)
    for (let x = 0; x < w; x++) {
      const v = inside(x + 0.5, y + 0.5) ? 235 : 45;
      const j = (y * w + x) * 4;
      data[j] = data[j + 1] = data[j + 2] = v;
      data[j + 3] = 255;
    }
  return { w, h, data };
}

const dist = (a: Pt, b: Pt) => Math.hypot(a.x - b.x, a.y - b.y);

const tilted: Quad = [
  { x: 180, y: 140 },
  { x: 1040, y: 215 },
  { x: 960, y: 1460 },
  { x: 110, y: 1385 },
];

describe("detectPageQuad", () => {
  it("finds a tilted page's corners", () => {
    const { quad, confident } = detectPageQuad(photoWithPage(1200, 1600, tilted));
    const tol = 0.015 * Math.hypot(1200, 1600);
    quad.forEach((p, i) => expect(dist(p, tilted[i])).toBeLessThan(tol));
    expect(confident).toBe(true);
  });

  it("returns an in-bounds, not-confident quad when the page runs off the frame", () => {
    const cut: Quad = [
      { x: 300, y: 140 },
      { x: 1400, y: 160 },
      { x: 1400, y: 1460 },
      { x: 260, y: 1440 },
    ];
    const { quad, confident } = detectPageQuad(photoWithPage(1200, 1600, cut));
    expect(confident).toBe(false);
    for (const p of quad) {
      expect(p.x).toBeGreaterThanOrEqual(0);
      expect(p.x).toBeLessThanOrEqual(1200);
      expect(p.y).toBeGreaterThanOrEqual(0);
      expect(p.y).toBeLessThanOrEqual(1600);
    }
  });
});

describe("orderQuad", () => {
  it("untangles handles dragged past each other", () => {
    const crossed = [tilted[1], tilted[0], tilted[2], tilted[3]]; // TL and TR swapped
    expect(orderQuad(crossed)).toEqual(tilted);
  });
});

describe("rotateQuad + pageSizeFor", () => {
  it("a quarter turn flips portrait to landscape", () => {
    expect(pageSizeFor(tilted)).toEqual({ orientation: "portrait", w: 2550, h: 3300 });
    expect(pageSizeFor(rotateQuad(tilted, 1))).toEqual({ orientation: "landscape", w: 3300, h: 2550 });
    expect(pageSizeFor(rotateQuad(tilted, 2)).orientation).toBe("portrait");
  });
});

describe("homography", () => {
  it("maps each source corner onto its destination", () => {
    const dst: Quad = [
      { x: 0, y: 0 },
      { x: 2550, y: 0 },
      { x: 2550, y: 3300 },
      { x: 0, y: 3300 },
    ];
    const H = homography(tilted, dst);
    tilted.forEach((p, i) => {
      const w = H[6] * p.x + H[7] * p.y + H[8];
      const x = (H[0] * p.x + H[1] * p.y + H[2]) / w;
      const y = (H[3] * p.x + H[4] * p.y + H[5]) / w;
      expect(Math.abs(x - dst[i].x)).toBeLessThan(0.01);
      expect(Math.abs(y - dst[i].y)).toBeLessThan(0.01);
    });
  });
});

describe("warp", () => {
  it("fills the output with the page, leaving no background at the borders", () => {
    const out = warp(photoWithPage(1200, 1600, tilted), tilted, 255, 330);
    let sum = 0, n = 0;
    for (let y = 0; y < out.h; y++)
      for (let x = 0; x < out.w; x++) {
        if (x >= 10 && x < out.w - 10 && y >= 10 && y < out.h - 10) continue;
        sum += out.data[(y * out.w + x) * 4];
        n++;
      }
    expect(sum / n).toBeGreaterThan(200);
  });
});
