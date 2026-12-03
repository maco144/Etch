// Where the verify stamp goes: the auto-found blank spot on the last page, else
// where the person placed it on that same page, else the bottom margin.

import type { FieldLocation } from "../etch";
import { STAMP_H_PT, STAMP_W_PT } from "./checks";

export type Rect = { x: number; y: number; width: number; height: number };
/** A manual placement (or removal, rect = null) made while page `key` was last. */
export type ManualStamp = { key: string; rect: Rect | null };

export function pagePt(o: "portrait" | "landscape") {
  return o === "portrait" ? { w: 612, h: 792 } : { w: 792, h: 612 };
}

export function resolveStamp(args: {
  lastKey: string | undefined;
  lastSpot: FieldLocation | null;
  orientation: "portrait" | "landscape";
  pageCount: number;
  manual?: ManualStamp;
}): FieldLocation | null {
  if (!args.pageCount || args.lastKey === undefined) return null;
  const page = args.pageCount;
  if (args.lastSpot) return { ...args.lastSpot, page };
  const pt = pagePt(args.orientation);
  const manual = args.manual?.key === args.lastKey ? args.manual : undefined;
  if (manual && manual.rect === null) return null;
  const r = manual?.rect ?? { x: (pt.w - STAMP_W_PT) / 2, y: pt.h - STAMP_H_PT - 12, width: STAMP_W_PT, height: STAMP_H_PT };
  const width = Math.min(r.width, pt.w), height = Math.min(r.height, pt.h);
  return {
    page,
    width,
    height,
    x: Math.min(Math.max(0, r.x), pt.w - width),
    y: Math.min(Math.max(0, r.y), pt.h - height),
  };
}
