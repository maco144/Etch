// Page geometry: find the sheet in a photo, then warp it flat onto a US Letter
// page at 300 dpi.

import { components, dilate, erode, otsu, resizeArea, toGray, type Rgba } from "./raster";

export type Pt = { x: number; y: number };
/** TL, TR, BR, BL in source-pixel coordinates. */
export type Quad = [Pt, Pt, Pt, Pt];

export type PageSize =
  | { orientation: "portrait"; w: 2550; h: 3300 }
  | { orientation: "landscape"; w: 3300; h: 2550 };

const DETECT_MAX = 1000;

/** TL=argmin(x+y), BR=argmax(x+y), TR=argmin(y−x), BL=argmax(y−x). */
export function orderQuad(pts: Pt[]): Quad {
  let tl = pts[0], br = pts[0], tr = pts[0], bl = pts[0];
  for (const p of pts) {
    if (p.x + p.y < tl.x + tl.y) tl = p;
    if (p.x + p.y > br.x + br.y) br = p;
    if (p.y - p.x < tr.y - tr.x) tr = p;
    if (p.y - p.x > bl.y - bl.x) bl = p;
  }
  return [tl, tr, br, bl];
}

export function detectPageQuad(img: Rgba): { quad: Quad; confident: boolean } {
  const scale = Math.min(1, DETECT_MAX / Math.max(img.w, img.h));
  const sw = Math.max(1, Math.round(img.w * scale)), sh = Math.max(1, Math.round(img.h * scale));
  const small = resizeArea(toGray(img), sw, sh);
  const t = otsu(small);
  const bin = { w: sw, h: sh, data: small.data.map((v) => (v > t ? 255 : 0)) };
  const closed = erode(dilate(bin, 15), 15);
  const mask = new Uint8Array(sw * sh);
  for (let i = 0; i < mask.length; i++) mask[i] = closed.data[i] ? 1 : 0;
  const { labels, stats } = components(mask, sw, sh);

  const whole: Quad = [
    { x: 0, y: 0 },
    { x: img.w, y: 0 },
    { x: img.w, y: img.h },
    { x: 0, y: img.h },
  ];
  let best = 0;
  for (let i = 1; i < stats.length; i++) if (stats[i].area > (stats[best]?.area ?? 0)) best = i;
  if (best === 0) return { quad: whole, confident: false };

  const pts: Pt[] = [];
  for (let y = 0; y < sh; y++)
    for (let x = 0; x < sw; x++) if (labels[y * sw + x] === best) pts.push({ x, y });
  const q = orderQuad(pts);
  const sx = img.w / sw, sy = img.h / sh;
  const quad = q.map((p) => ({
    x: Math.min(img.w, Math.max(0, (p.x + 0.5) * sx)),
    y: Math.min(img.h, Math.max(0, (p.y + 0.5) * sy)),
  })) as Quad;

  const s = stats[best];
  const touches = s.x === 0 || s.y === 0 || s.x + s.w >= sw || s.y + s.h >= sh;
  const confident = !touches && s.area >= 0.25 * sw * sh;
  return { quad, confident };
}

/** Relabel corners so the warped output is rotated 90°·n clockwise. */
export function rotateQuad(q: Quad, quarterTurns: 1 | 2 | 3): Quad {
  let r = q;
  for (let i = 0; i < quarterTurns; i++) r = [r[3], r[0], r[1], r[2]];
  return r;
}

export function pageSizeFor(q: Quad): PageSize {
  const len = (a: Pt, b: Pt) => Math.hypot(a.x - b.x, a.y - b.y);
  const width = (len(q[0], q[1]) + len(q[3], q[2])) / 2;
  const height = (len(q[0], q[3]) + len(q[1], q[2])) / 2;
  return width > height
    ? { orientation: "landscape", w: 3300, h: 2550 }
    : { orientation: "portrait", w: 2550, h: 3300 };
}

/** 3×3 row-major homography mapping src corners to dst corners. */
export function homography(src: Quad, dst: Quad): Float64Array {
  const A: number[][] = [];
  for (let i = 0; i < 4; i++) {
    const { x, y } = src[i], { x: u, y: v } = dst[i];
    A.push([x, y, 1, 0, 0, 0, -u * x, -u * y, u]);
    A.push([0, 0, 0, x, y, 1, -v * x, -v * y, v]);
  }
  // Gauss-Jordan with partial pivoting on the 8×9 augmented system.
  for (let c = 0; c < 8; c++) {
    let piv = c;
    for (let r = c + 1; r < 8; r++) if (Math.abs(A[r][c]) > Math.abs(A[piv][c])) piv = r;
    [A[c], A[piv]] = [A[piv], A[c]];
    const d = A[c][c];
    if (Math.abs(d) < 1e-12) throw new Error("degenerate quad");
    for (let k = c; k < 9; k++) A[c][k] /= d;
    for (let r = 0; r < 8; r++) {
      if (r === c) continue;
      const f = A[r][c];
      if (f) for (let k = c; k < 9; k++) A[r][k] -= f * A[c][k];
    }
  }
  const H = new Float64Array(9);
  for (let i = 0; i < 8; i++) H[i] = A[i][8];
  H[8] = 1;
  return H;
}

/** Warp the quad onto a w×h image (inverse mapping, bilinear, white outside the photo). */
export function warp(img: Rgba, q: Quad, w: number, h: number): Rgba {
  const rect: Quad = [
    { x: 0, y: 0 },
    { x: w, y: 0 },
    { x: w, y: h },
    { x: 0, y: h },
  ];
  const H = homography(rect, q);
  const out = new Uint8ClampedArray(w * h * 4);
  const src = img.data, sw = img.w, sh = img.h;
  for (let y = 0; y < h; y++) {
    const fy = y + 0.5;
    for (let x = 0; x < w; x++) {
      const fx = x + 0.5;
      const d = H[6] * fx + H[7] * fy + H[8];
      const sx = (H[0] * fx + H[1] * fy + H[2]) / d - 0.5;
      const sy = (H[3] * fx + H[4] * fy + H[5]) / d - 0.5;
      const j = (y * w + x) * 4;
      if (sx < -0.5 || sy < -0.5 || sx > sw - 0.5 || sy > sh - 0.5) {
        out[j] = out[j + 1] = out[j + 2] = out[j + 3] = 255;
        continue;
      }
      const x0 = Math.max(0, Math.min(sw - 1, Math.floor(sx))), y0 = Math.max(0, Math.min(sh - 1, Math.floor(sy)));
      const x1 = Math.min(sw - 1, x0 + 1), y1 = Math.min(sh - 1, y0 + 1);
      const tx = Math.max(0, Math.min(1, sx - x0)), ty = Math.max(0, Math.min(1, sy - y0));
      const i00 = (y0 * sw + x0) * 4, i10 = (y0 * sw + x1) * 4, i01 = (y1 * sw + x0) * 4, i11 = (y1 * sw + x1) * 4;
      for (let c = 0; c < 3; c++) {
        const top = src[i00 + c] * (1 - tx) + src[i10 + c] * tx;
        const bot = src[i01 + c] * (1 - tx) + src[i11 + c] * tx;
        out[j + c] = top * (1 - ty) + bot * ty;
      }
      out[j + 3] = 255;
    }
  }
  return { w, h, data: out };
}
