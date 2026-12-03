import { beforeAll, describe, expect, it } from "vitest";
import type { Rgba } from "./raster";
import { cleanTone } from "./tone";

const W = 400, H = 400;
type RGB = [number, number, number];

// Regions on the synthetic page (x0, y0, x1, y1).
const BLACK = [40, 30, 360, 36] as const;
const GREY_BAND = [20, 60, 380, 120] as const;
const BLUE = [40, 150, 360, 156] as const;
const RED = [40, 180, 360, 186] as const;
const PENCIL = [40, 210, 360, 213] as const;
const HIGHLIGHT = [40, 250, 360, 280] as const;
const BLUE_ON_HL = [100, 262, 300, 267] as const;
// A light pen stroke blended into the highlighter (30% blue ink over yellow): the
// real CY 925 photo has these, and they read as "yellow-green" in HSV.
const FAINT_ON_HL = [100, 272, 300, 276] as const;

function inRect(x: number, y: number, r: readonly number[]) {
  return x >= r[0] && x < r[2] && y >= r[1] && y < r[3];
}

/** Paper lit from the left: 200 at x=0 rising to 245 at the right edge. */
function syntheticPage(): Rgba {
  const data = new Uint8ClampedArray(W * H * 4);
  for (let y = 0; y < H; y++)
    for (let x = 0; x < W; x++) {
      const light = (200 + (45 * x) / (W - 1)) / 245; // 0.816 … 1
      let c: RGB = [245, 245, 245];
      if (inRect(x, y, GREY_BAND)) c = [185, 185, 185];
      if (inRect(x, y, HIGHLIGHT)) c = [240, 235, 90];
      if (inRect(x, y, BLACK)) c = [25, 25, 25];
      if (inRect(x, y, BLUE)) c = [40, 50, 160];
      if (inRect(x, y, RED)) c = [180, 30, 30];
      if (inRect(x, y, PENCIL)) c = [170, 170, 170];
      if (inRect(x, y, BLUE_ON_HL)) c = [35, 60, 110];
      if (inRect(x, y, FAINT_ON_HL)) c = [180, 180, 111];
      const j = (y * W + x) * 4;
      data[j] = c[0] * light;
      data[j + 1] = c[1] * light;
      data[j + 2] = c[2] * light;
      data[j + 3] = 255;
    }
  return { w: W, h: H, data };
}

let out: Rgba;
let mask: Uint8Array;
const px = (x: number, y: number): RGB => {
  const j = (y * W + x) * 4;
  return [out.data[j], out.data[j + 1], out.data[j + 2]];
};
const lum = ([r, g, b]: RGB) => 0.299 * r + 0.587 * g + 0.114 * b;
const mid = (r: readonly number[]) => [Math.floor((r[0] + r[2]) / 2), Math.floor((r[1] + r[3]) / 2)] as const;

beforeAll(() => {
  const res = cleanTone(syntheticPage());
  out = res.image;
  mask = res.highlight;
});

describe("cleanTone", () => {
  it("turns paper pure white at both ends of the lighting gradient", () => {
    expect(px(5, 300)).toEqual([255, 255, 255]);
    expect(px(395, 300)).toEqual([255, 255, 255]);
  });

  it("keeps black print black", () => {
    expect(lum(px(...mid(BLACK)))).toBeLessThan(40);
  });

  it("keeps a printed grey band visible", () => {
    const l = lum(px(...mid(GREY_BAND)));
    expect(l).toBeGreaterThan(120);
    expect(l).toBeLessThan(230);
  });

  it("keeps blue ink blue", () => {
    const p = px(...mid(BLUE));
    expect(p[2]).toBeGreaterThan(p[0] + 40);
    expect(lum(p)).toBeLessThan(140);
  });

  it("keeps red ink red (does not erase it like the highlighter)", () => {
    const p = px(...mid(RED));
    expect(p[0]).toBeGreaterThan(p[2] + 40);
    expect(lum(p)).toBeLessThan(170);
  });

  it("keeps pencil visible", () => {
    expect(lum(px(...mid(PENCIL)))).toBeLessThan(200);
  });

  it("removes highlighter and reports it in the mask", () => {
    expect(px(60, 252)).toEqual([255, 255, 255]);
    expect(mask[252 * W + 60]).toBe(1);
    expect(mask[300 * W + 60]).toBe(0);
  });

  it("keeps pen written over highlighter", () => {
    expect(lum(px(...mid(BLUE_ON_HL)))).toBeLessThan(150);
  });

  it("keeps a light pen stroke that blends into the highlighter", () => {
    expect(lum(px(...mid(FAINT_ON_HL)))).toBeLessThan(200);
    expect(mask[274 * W + 200]).toBe(1);
  });
});
