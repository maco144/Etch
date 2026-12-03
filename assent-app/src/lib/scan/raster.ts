// Minimal raster toolkit for the paper-intake scanner. Plain typed arrays, no
// per-pixel objects: these run on 8–10 MP images inside a Web Worker on phones.

/** One byte per pixel. */
export interface Gray {
  w: number;
  h: number;
  data: Uint8ClampedArray;
}

/** ImageData layout: RGBA, four bytes per pixel. */
export interface Rgba {
  w: number;
  h: number;
  data: Uint8ClampedArray;
}

export interface ComponentStat {
  area: number;
  x: number;
  y: number;
  w: number;
  h: number;
}

export function toGray(img: Rgba): Gray {
  const n = img.w * img.h;
  const out = new Uint8ClampedArray(n);
  const d = img.data;
  for (let i = 0, j = 0; i < n; i++, j += 4) {
    out[i] = 0.299 * d[j] + 0.587 * d[j + 1] + 0.114 * d[j + 2];
  }
  return { w: img.w, h: img.h, data: out };
}

/** Resample one channel plane (stride = channels). Area average down, bilinear up. */
function resizePlane(
  src: Uint8ClampedArray, sw: number, sh: number, dw: number, dh: number,
  ch: number, c: number, dst: Uint8ClampedArray,
): void {
  const fx = sw / dw, fy = sh / dh;
  if (fx >= 1 && fy >= 1) {
    for (let y = 0; y < dh; y++) {
      const y0 = Math.floor(y * fy), y1 = Math.max(y0 + 1, Math.floor((y + 1) * fy));
      for (let x = 0; x < dw; x++) {
        const x0 = Math.floor(x * fx), x1 = Math.max(x0 + 1, Math.floor((x + 1) * fx));
        let sum = 0;
        for (let yy = y0; yy < y1; yy++) {
          let k = (yy * sw + x0) * ch + c;
          for (let xx = x0; xx < x1; xx++, k += ch) sum += src[k];
        }
        dst[(y * dw + x) * ch + c] = sum / ((y1 - y0) * (x1 - x0));
      }
    }
    return;
  }
  for (let y = 0; y < dh; y++) {
    const sy = Math.min(sh - 1, Math.max(0, (y + 0.5) * fy - 0.5));
    const y0 = Math.floor(sy), y1 = Math.min(sh - 1, y0 + 1), ty = sy - y0;
    for (let x = 0; x < dw; x++) {
      const sx = Math.min(sw - 1, Math.max(0, (x + 0.5) * fx - 0.5));
      const x0 = Math.floor(sx), x1 = Math.min(sw - 1, x0 + 1), tx = sx - x0;
      const a = src[(y0 * sw + x0) * ch + c], b = src[(y0 * sw + x1) * ch + c];
      const p = src[(y1 * sw + x0) * ch + c], q = src[(y1 * sw + x1) * ch + c];
      dst[(y * dw + x) * ch + c] = (a * (1 - tx) + b * tx) * (1 - ty) + (p * (1 - tx) + q * tx) * ty;
    }
  }
}

export function resizeArea(img: Gray, w: number, h: number): Gray {
  const out = new Uint8ClampedArray(w * h);
  resizePlane(img.data, img.w, img.h, w, h, 1, 0, out);
  return { w, h, data: out };
}

export function resizeRgba(img: Rgba, w: number, h: number): Rgba {
  const out = new Uint8ClampedArray(w * h * 4);
  for (let c = 0; c < 4; c++) resizePlane(img.data, img.w, img.h, w, h, 4, c, out);
  return { w, h, data: out };
}

export function otsu(img: Gray): number {
  const hist = new Float64Array(256);
  for (const v of img.data) hist[v]++;
  const total = img.data.length;
  let sumAll = 0;
  for (let i = 0; i < 256; i++) sumAll += i * hist[i];
  let wB = 0, sumB = 0, best = 0, thresh = 0;
  for (let t = 0; t < 256; t++) {
    wB += hist[t];
    if (wB === 0) continue;
    const wF = total - wB;
    if (wF === 0) break;
    sumB += t * hist[t];
    const mB = sumB / wB, mF = (sumAll - sumB) / wF;
    const between = wB * wF * (mB - mF) ** 2;
    if (between > best) {
      best = between;
      thresh = t;
    }
  }
  // Midpoint of the plateau would be nicer; the first maximum lands on the
  // lower class edge, so nudge it up into the gap.
  return thresh + 0.5;
}

/** Separable square max (dilate) or min (erode) filter, k odd. Edges clamp. */
function morph(img: Gray, k: number, isMax: boolean): Gray {
  const { w, h } = img;
  const r = k >> 1;
  const tmp = new Uint8ClampedArray(w * h);
  const out = new Uint8ClampedArray(w * h);
  const pick = isMax ? Math.max : Math.min;
  for (let y = 0; y < h; y++) {
    const row = y * w;
    for (let x = 0; x < w; x++) {
      let v = img.data[row + x];
      const a = Math.max(0, x - r), b = Math.min(w - 1, x + r);
      for (let xx = a; xx <= b; xx++) v = pick(v, img.data[row + xx]);
      tmp[row + x] = v;
    }
  }
  for (let x = 0; x < w; x++) {
    for (let y = 0; y < h; y++) {
      let v = tmp[y * w + x];
      const a = Math.max(0, y - r), b = Math.min(h - 1, y + r);
      for (let yy = a; yy <= b; yy++) v = pick(v, tmp[yy * w + x]);
      out[y * w + x] = v;
    }
  }
  return { w, h, data: out };
}

export function dilate(img: Gray, k: number): Gray {
  return morph(img, k, true);
}

export function erode(img: Gray, k: number): Gray {
  return morph(img, k, false);
}

/** Three passes of a running-sum box blur of radius r ≈ gaussian. */
export function boxBlur(img: Float32Array, w: number, h: number, r: number): Float32Array {
  let a = Float32Array.from(img);
  let b = new Float32Array(w * h);
  const pass = (src: Float32Array, dst: Float32Array, horizontal: boolean) => {
    const lines = horizontal ? h : w, len = horizontal ? w : h;
    const at = (line: number, i: number) => (horizontal ? line * w + i : i * w + line);
    const span = 2 * r + 1;
    for (let line = 0; line < lines; line++) {
      let acc = 0;
      for (let i = -r; i <= r; i++) acc += src[at(line, Math.min(len - 1, Math.max(0, i)))];
      for (let i = 0; i < len; i++) {
        dst[at(line, i)] = acc / span;
        acc += src[at(line, Math.min(len - 1, i + r + 1))] - src[at(line, Math.max(0, i - r))];
      }
    }
  };
  for (let n = 0; n < 3; n++) {
    pass(a, b, true);
    pass(b, a, false);
  }
  return a;
}

/** 8-connected component labelling. Label 0 = background; stats[0] is unused. */
export function components(
  mask: Uint8Array, w: number, h: number,
): { labels: Int32Array; stats: ComponentStat[] } {
  const labels = new Int32Array(w * h);
  const stats: ComponentStat[] = [{ area: 0, x: 0, y: 0, w: 0, h: 0 }];
  const stack = new Int32Array(w * h);
  let next = 1;
  for (let start = 0; start < w * h; start++) {
    if (!mask[start] || labels[start]) continue;
    let top = 0, area = 0;
    let minX = w, minY = h, maxX = -1, maxY = -1;
    stack[top++] = start;
    labels[start] = next;
    while (top > 0) {
      const p = stack[--top];
      const px = p % w, py = (p - px) / w;
      area++;
      if (px < minX) minX = px;
      if (px > maxX) maxX = px;
      if (py < minY) minY = py;
      if (py > maxY) maxY = py;
      for (let dy = -1; dy <= 1; dy++) {
        const ny = py + dy;
        if (ny < 0 || ny >= h) continue;
        for (let dx = -1; dx <= 1; dx++) {
          const nx = px + dx;
          if (nx < 0 || nx >= w) continue;
          const q = ny * w + nx;
          if (mask[q] && !labels[q]) {
            labels[q] = next;
            stack[top++] = q;
          }
        }
      }
    }
    stats.push({ area, x: minX, y: minY, w: maxX - minX + 1, h: maxY - minY + 1 });
    next++;
  }
  return { labels, stats };
}
