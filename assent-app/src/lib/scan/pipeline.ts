// One photo in, one clean 300 dpi page out. Pure: runs in the worker and in tests.

import type { FieldLocation } from "../etch";
import { emptyHighlights, findStampSpot, removeSpecks, type Box } from "./checks";
import { pageSizeFor, rotateQuad, warp, type Quad } from "./geometry";
import { resizeRgba, type Rgba } from "./raster";
import { cleanTone } from "./tone";

export const MAX_PHOTO_EDGE = 3300;

export interface ProcessedPage {
  page: Rgba;
  orientation: "portrait" | "landscape";
  emptyHighlights: Box[];
  /** Blank spot for the verify stamp, with page = 1; the caller sets the real page number. */
  stampSpot: FieldLocation | null;
}

/** Scale a photo (and nothing else) so its long edge is at most MAX_PHOTO_EDGE. */
export function limitPhoto(photo: Rgba): { photo: Rgba; scale: number } {
  const scale = Math.min(1, MAX_PHOTO_EDGE / Math.max(photo.w, photo.h));
  if (scale === 1) return { photo, scale };
  return { photo: resizeRgba(photo, Math.round(photo.w * scale), Math.round(photo.h * scale)), scale };
}

export function processPage(photo: Rgba, quad: Quad, quarterTurns: 0 | 1 | 2 | 3): ProcessedPage {
  const limited = limitPhoto(photo);
  let q = quad.map((p) => ({ x: p.x * limited.scale, y: p.y * limited.scale })) as Quad;
  if (quarterTurns) q = rotateQuad(q, quarterTurns);
  const size = pageSizeFor(q);
  const flat = warp(limited.photo, q, size.w, size.h);
  const { image, highlight } = cleanTone(flat);
  const page = removeSpecks(image);
  return {
    page,
    orientation: size.orientation,
    emptyHighlights: emptyHighlights(page, highlight),
    stampSpot: findStampSpot(page, 1),
  };
}
