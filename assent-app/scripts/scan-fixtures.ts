// Run real photos through the scan engine in Node and write the cleaned pages,
// for tuning by eye. Photos stay outside the repo (they carry personal details).
//
//   npm run scan:fixtures -- photo1.jpg photo2.jpg --out /tmp/scan-out [--quads quads.json]
//
// quads.json (optional) maps a photo's basename to 8 numbers, TL TR BR BL as
// x,y pairs in photo pixels: what a person would set by dragging corners.

import { readFileSync, writeFileSync, mkdirSync } from "node:fs";
import { basename, join } from "node:path";
import jpeg from "jpeg-js";
import { detectPageQuad, type Quad } from "../src/lib/scan/geometry";
import { limitPhoto, processPage } from "../src/lib/scan/pipeline";

const args = process.argv.slice(2);
const outIdx = args.indexOf("--out");
const quadsIdx = args.indexOf("--quads");
if (outIdx < 0) {
  console.error("usage: scan-fixtures <photo.jpg>... --out <dir> [--quads quads.json]");
  process.exit(2);
}
const outDir = args[outIdx + 1];
const quads: Record<string, number[]> = quadsIdx >= 0 ? JSON.parse(readFileSync(args[quadsIdx + 1], "utf8")) : {};
const photos = args.filter((a, i) => !a.startsWith("--") && i !== outIdx + 1 && i !== quadsIdx + 1);
mkdirSync(outDir, { recursive: true });

for (const path of photos) {
  const t0 = Date.now();
  const raw = jpeg.decode(readFileSync(path), { useTArray: true, maxMemoryUsageInMB: 2048 });
  const full = { w: raw.width, h: raw.height, data: new Uint8ClampedArray(raw.data.buffer) };
  const { photo, scale } = limitPhoto(full);
  const name = basename(path);
  const detected = detectPageQuad(photo);
  let quad: Quad = detected.quad;
  if (quads[name]) {
    const n = quads[name].map((v) => v * scale);
    quad = [
      { x: n[0], y: n[1] },
      { x: n[2], y: n[3] },
      { x: n[4], y: n[5] },
      { x: n[6], y: n[7] },
    ];
  }
  const res = processPage(photo, quad, 0);
  const out = jpeg.encode({ data: Buffer.from(res.page.data.buffer), width: res.page.w, height: res.page.h }, 85);
  const file = join(outDir, name.replace(/\.\w+$/, "") + ".clean.jpg");
  writeFileSync(file, out.data);
  console.log(
    JSON.stringify({
      photo: name,
      detected: detected.quad.map((p) => [Math.round(p.x / scale), Math.round(p.y / scale)]),
      confident: detected.confident,
      used_manual_quad: Boolean(quads[name]),
      orientation: res.orientation,
      empty_highlights: res.emptyHighlights.length,
      stamp_spot: res.stampSpot,
      jpeg_kb: Math.round(out.data.length / 1024),
      ms: Date.now() - t0,
      out: file,
    }),
  );
}
