// Post-tone passes on a cleaned 300 dpi page: drop isolated specks, find
// highlighted spots nobody wrote in, and find blank room for the verify stamp.

import type { FieldLocation } from "../etch";
import { components, dilate, erode, type Rgba } from "./raster";

export type Box = { x: number; y: number; w: number; h: number };

const PX_PER_PT = 300 / 72;

const SPECK_MAX_AREA = 120;
const SPECK_CLEARANCE = 40;
const SPECK_INK_L = 160;

const HL_CLOSE_K = 15;
const HL_MIN_AREA = 1500;
const HL_MIN_W = 60;
const HL_SEARCH_UP_EXTRA = 40; // search above the spot: its own height + this
const HL_SEARCH_SIDE = 10;
const HL_INK_L = 140;
const HL_MIN_INK_SHARE = 0.004;

export const STAMP_W_PT = 220;
export const STAMP_H_PT = 68;
const STAMP_MARGIN_PX = 40;
const STAMP_STEP_PX = 25;
const STAMP_WHITE_L = 235;

function lumAt(d: Uint8ClampedArray, i: number): number {
  const j = i * 4;
  return 0.299 * d[j] + 0.587 * d[j + 1] + 0.114 * d[j + 2];
}

/** Summed-area table over a 0/1 mask, (w+1)×(h+1). Counts ≤ w·h fit in 32 bits. */
function integral(mask: Uint8Array, w: number, h: number): Uint32Array {
  const S = new Uint32Array((w + 1) * (h + 1));
  for (let y = 0; y < h; y++) {
    let row = 0;
    for (let x = 0; x < w; x++) {
      row += mask[y * w + x];
      S[(y + 1) * (w + 1) + x + 1] = S[y * (w + 1) + x + 1] + row;
    }
  }
  return S;
}

/** Sum over [x0,x1) × [y0,y1), clamped to the image. */
function boxSum(S: Uint32Array, w: number, h: number, x0: number, y0: number, x1: number, y1: number): number {
  x0 = Math.max(0, x0); y0 = Math.max(0, y0);
  x1 = Math.min(w, x1); y1 = Math.min(h, y1);
  if (x1 <= x0 || y1 <= y0) return 0;
  const W = w + 1;
  return S[y1 * W + x1] - S[y0 * W + x1] - S[y1 * W + x0] + S[y0 * W + x0];
}

function inkMask(img: Rgba, maxL: number): Uint8Array {
  const n = img.w * img.h;
  const m = new Uint8Array(n);
  for (let i = 0; i < n; i++) m[i] = lumAt(img.data, i) < maxL ? 1 : 0;
  return m;
}

export function removeSpecks(img: Rgba): Rgba {
  const { w, h } = img;
  const mask = inkMask(img, SPECK_INK_L);
  const S = integral(mask, w, h);
  const { labels, stats } = components(mask, w, h);
  const out = new Uint8ClampedArray(img.data);
  const drop = new Uint8Array(stats.length);
  for (let i = 1; i < stats.length; i++) {
    const s = stats[i];
    if (s.area >= SPECK_MAX_AREA) continue;
    const c = SPECK_CLEARANCE;
    const around = boxSum(S, w, h, s.x - c, s.y - c, s.x + s.w + c, s.y + s.h + c);
    if (around === s.area) drop[i] = 1;
  }
  for (let p = 0; p < labels.length; p++) {
    if (drop[labels[p]]) {
      const j = p * 4;
      out[j] = out[j + 1] = out[j + 2] = 255;
    }
  }
  return { w, h, data: out };
}

export function emptyHighlights(img: Rgba, highlight: Uint8Array): Box[] {
  const { w, h } = img;
  let any = false;
  for (let i = 0; i < highlight.length; i++) if (highlight[i]) { any = true; break; }
  if (!any) return [];

  const g = { w, h, data: new Uint8ClampedArray(w * h) };
  for (let i = 0; i < highlight.length; i++) g.data[i] = highlight[i] ? 255 : 0;
  const closed = erode(dilate(g, HL_CLOSE_K), HL_CLOSE_K);
  const m = new Uint8Array(w * h);
  for (let i = 0; i < m.length; i++) m[i] = closed.data[i] ? 1 : 0;
  const { stats } = components(m, w, h);

  const S = integral(inkMask(img, HL_INK_L), w, h);
  const empty: Box[] = [];
  for (let i = 1; i < stats.length; i++) {
    const s = stats[i];
    if (s.area < HL_MIN_AREA || s.w < HL_MIN_W) continue;
    // People write on or just above a highlighted line; printed labels usually
    // sit under it, so the search box never extends downward.
    const x0 = s.x - HL_SEARCH_SIDE, x1 = s.x + s.w + HL_SEARCH_SIDE;
    const y0 = s.y - (s.h + HL_SEARCH_UP_EXTRA), y1 = s.y + s.h;
    const area = (Math.min(w, x1) - Math.max(0, x0)) * (Math.min(h, y1) - Math.max(0, y0));
    const dark = boxSum(S, w, h, x0, y0, x1, y1);
    if (dark / area < HL_MIN_INK_SHARE) empty.push({ x: s.x, y: s.y, w: s.w, h: s.h });
  }
  return empty;
}

/** Lowest, then rightmost, all-white window for the stamp; null if none. */
export function findStampSpot(img: Rgba, page: number): FieldLocation | null {
  const { w, h } = img;
  const sw = Math.ceil(STAMP_W_PT * PX_PER_PT), sh = Math.ceil(STAMP_H_PT * PX_PER_PT);
  const S = integral(inkMask(img, STAMP_WHITE_L), w, h);
  const m = STAMP_MARGIN_PX;
  for (let y = h - m - sh; y >= m; y -= STAMP_STEP_PX) {
    for (let x = w - m - sw; x >= m; x -= STAMP_STEP_PX) {
      if (boxSum(S, w, h, x, y, x + sw, y + sh) === 0) {
        return { page, x: x / PX_PER_PT, y: y / PX_PER_PT, width: STAMP_W_PT, height: STAMP_H_PT };
      }
    }
  }
  return null;
}
