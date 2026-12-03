import { describe, expect, it } from "vitest";
import { components, dilate, erode, otsu, resizeArea, type Gray } from "./raster";

function gray(w: number, h: number, f: (x: number, y: number) => number): Gray {
  const data = new Uint8ClampedArray(w * h);
  for (let y = 0; y < h; y++) for (let x = 0; x < w; x++) data[y * w + x] = f(x, y);
  return { w, h, data };
}

describe("otsu", () => {
  it("splits a two-level image between its levels", () => {
    const t = otsu(gray(20, 20, (x) => (x < 10 ? 40 : 220)));
    expect(t).toBeGreaterThan(40);
    expect(t).toBeLessThan(220);
  });
});

describe("morphology", () => {
  it("dilates a single white pixel into a k×k square", () => {
    const out = dilate(gray(11, 11, (x, y) => (x === 5 && y === 5 ? 255 : 0)), 5);
    let n = 0;
    for (let y = 0; y < 11; y++)
      for (let x = 0; x < 11; x++) {
        const on = out.data[y * 11 + x] === 255;
        if (on) n++;
        expect(on).toBe(Math.abs(x - 5) <= 2 && Math.abs(y - 5) <= 2);
      }
    expect(n).toBe(25);
  });

  it("erode after dilate restores a square (closing)", () => {
    const sq = gray(60, 60, (x, y) => (x >= 20 && x < 40 && y >= 20 && y < 40 ? 255 : 0));
    const back = erode(dilate(sq, 5), 5);
    expect(Array.from(back.data)).toEqual(Array.from(sq.data));
  });
});

describe("components", () => {
  it("labels two separate blobs with their areas", () => {
    const w = 30, h = 10;
    const mask = new Uint8Array(w * h);
    for (let y = 1; y < 4; y++) for (let x = 1; x < 5; x++) mask[y * w + x] = 1; // 12
    for (let y = 5; y < 9; y++) for (let x = 20; x < 25; x++) mask[y * w + x] = 1; // 20
    const { stats, labels } = components(mask, w, h);
    const areas = stats.slice(1).map((s) => s.area).sort((a, b) => a - b);
    expect(areas).toEqual([12, 20]);
    expect(labels[0]).toBe(0);
    const big = stats.findIndex((s, i) => i > 0 && s.area === 20);
    expect(stats[big]).toMatchObject({ x: 20, y: 5, w: 5, h: 4 });
  });
});

describe("resizeArea", () => {
  it("averages a checkerboard to mid grey", () => {
    const out = resizeArea(gray(4, 4, (x, y) => ((x + y) % 2 ? 255 : 0)), 2, 2);
    expect(out.w).toBe(2);
    for (const v of out.data) expect(Math.abs(v - 127.5)).toBeLessThan(1.5);
  });
});
