// Tone cleanup: flatten uneven phone lighting, remove yellow highlighter, and
// push paper to pure white while every pen colour (and pencil) survives.

import { boxBlur, dilate, resizeArea, type Gray, type Rgba } from "./raster";

// Highlighter band (HSV). Fluorescent yellow sits around 50–65°; the band is
// kept narrow so red, orange-brown and green ink are never mistaken for it.
const HL_HUE_MIN = 40;
const HL_HUE_MAX = 75;
const HL_SAT_MIN = 0.25;
const HL_VAL_MIN = 0.6;

// Prototype curve, applied to luminance: 255 * clip((L-90)/132)^2.1.
const CURVE_LO = 90;
const CURVE_SPAN = 222 - 90;
const CURVE_GAMMA = 2.1;
// How strongly a mark keeps its hue in proportion to how dark it is.
const CHROMA_GAIN = 1.5;

/** Lighting estimate for one channel: 1/8 downscale → max filter → blur → upscale. */
function background(plane: Gray): Float32Array {
  const sw = Math.max(1, Math.round(plane.w / 8)), sh = Math.max(1, Math.round(plane.h / 8));
  const small = dilate(resizeArea(plane, sw, sh), 17);
  const blurred = boxBlur(Float32Array.from(small.data), sw, sh, 6);
  const out = new Float32Array(plane.w * plane.h);
  const fx = sw / plane.w, fy = sh / plane.h;
  for (let y = 0; y < plane.h; y++) {
    const sy = Math.min(sh - 1, Math.max(0, (y + 0.5) * fy - 0.5));
    const y0 = Math.floor(sy), y1 = Math.min(sh - 1, y0 + 1), ty = sy - y0;
    for (let x = 0; x < plane.w; x++) {
      const sx = Math.min(sw - 1, Math.max(0, (x + 0.5) * fx - 0.5));
      const x0 = Math.floor(sx), x1 = Math.min(sw - 1, x0 + 1), tx = sx - x0;
      const top = blurred[y0 * sw + x0] * (1 - tx) + blurred[y0 * sw + x1] * tx;
      const bot = blurred[y1 * sw + x0] * (1 - tx) + blurred[y1 * sw + x1] * tx;
      out[y * plane.w + x] = top * (1 - ty) + bot * ty;
    }
  }
  return out;
}

function channel(img: Rgba, c: number): Gray {
  const n = img.w * img.h;
  const data = new Uint8ClampedArray(n);
  for (let i = 0; i < n; i++) data[i] = img.data[i * 4 + c];
  return { w: img.w, h: img.h, data };
}

function isHighlighter(r: number, g: number, b: number): boolean {
  const max = Math.max(r, g, b), min = Math.min(r, g, b);
  if (max === 0) return false;
  const v = max / 255, s = (max - min) / max;
  if (v < HL_VAL_MIN || s < HL_SAT_MIN) return false;
  const d = max - min;
  let hue: number;
  if (max === r) hue = 60 * (((g - b) / d) % 6);
  else if (max === g) hue = 60 * ((b - r) / d + 2);
  else hue = 60 * ((r - g) / d + 4);
  if (hue < 0) hue += 360;
  return hue >= HL_HUE_MIN && hue <= HL_HUE_MAX;
}

export function cleanTone(page: Rgba): { image: Rgba; highlight: Uint8Array } {
  const n = page.w * page.h;
  // Flatten one channel at a time into 8-bit planes: one full-size float plane
  // alive at a time instead of three (≈ 34 MB vs 100 MB at 300 dpi Letter).
  const flat = [0, 1, 2].map((c) => {
    const bg = background(channel(page, c));
    const plane = new Uint8ClampedArray(n);
    for (let i = 0; i < n; i++) plane[i] = (page.data[i * 4 + c] / (bg[i] + 1)) * 255;
    return plane;
  });
  const out = new Uint8ClampedArray(n * 4);
  const highlight = new Uint8Array(n);

  for (let i = 0, j = 0; i < n; i++, j += 4) {
    const r = flat[0][i];
    const g = flat[1][i];
    const b = flat[2][i];
    out[j + 3] = 255;
    if (isHighlighter(r, g, b)) {
      // Yellow highlighter is bright in red and green; pen crossing it pulls
      // those down while staying "yellow-ish" in hue. Measure darkness from
      // min(R, G) so pure highlighter goes white and the pen survives as grey.
      highlight[i] = 1;
      const v = 255 * Math.min(1, Math.max(0, (Math.min(r, g) - CURVE_LO) / CURVE_SPAN)) ** CURVE_GAMMA;
      out[j] = out[j + 1] = out[j + 2] = v;
      continue;
    }
    const L = 0.299 * r + 0.587 * g + 0.114 * b;
    const t = Math.min(1, Math.max(0, (L - CURVE_LO) / CURVE_SPAN));
    const Lp = 255 * t ** CURVE_GAMMA;
    const d = 1 - Lp / 255;
    out[j] = Lp + CHROMA_GAIN * d * (r - L);
    out[j + 1] = Lp + CHROMA_GAIN * d * (g - L);
    out[j + 2] = Lp + CHROMA_GAIN * d * (b - L);
  }
  return { image: { w: page.w, h: page.h, data: out }, highlight };
}
