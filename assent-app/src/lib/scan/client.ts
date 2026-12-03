// Main-thread side of the scanner: decode photos, talk to the worker, encode pages.

import type { Quad } from "./geometry";
import { MAX_PHOTO_EDGE, type ProcessedPage } from "./pipeline";
import type { Rgba } from "./raster";
import type { WorkerRequest, WorkerResponse } from "./worker";

export class ScanError extends Error {
  code: "unreadable" | "too-large" | "worker";
  constructor(code: ScanError["code"], message: string) {
    super(message);
    this.code = code;
    this.name = "ScanError";
  }
}

/** Decode a photo (EXIF orientation applied), scaled so its long edge ≤ MAX_PHOTO_EDGE. */
export async function decodePhoto(file: File): Promise<Rgba> {
  try {
    const bitmap = await createImageBitmap(file, { imageOrientation: "from-image" });
    const scale = Math.min(1, MAX_PHOTO_EDGE / Math.max(bitmap.width, bitmap.height));
    const w = Math.round(bitmap.width * scale), h = Math.round(bitmap.height * scale);
    const canvas = new OffscreenCanvas(w, h);
    const c = canvas.getContext("2d");
    if (!c) throw new Error("no 2d context");
    c.drawImage(bitmap, 0, 0, w, h);
    bitmap.close();
    const { data } = c.getImageData(0, 0, w, h);
    release(canvas);
    return { w, h, data };
  } catch {
    throw new ScanError("unreadable", "This photo couldn't be opened. Try taking it again, or pick a JPEG or PNG.");
  }
}

let worker: Worker | null = null;
let seq = 0;
const pending = new Map<number, { resolve: (v: unknown) => void; reject: (e: Error) => void }>();

function getWorker(): Worker {
  if (worker) return worker;
  worker = new Worker(new URL("./worker.ts", import.meta.url), { type: "module" });
  worker.onmessage = (e: MessageEvent<WorkerResponse>) => {
    const p = pending.get(e.data.id);
    if (!p) return;
    pending.delete(e.data.id);
    if (e.data.ok) p.resolve(e.data.result);
    else p.reject(new ScanError("worker", e.data.error));
  };
  worker.onerror = () => {
    for (const p of pending.values()) p.reject(new ScanError("worker", "The scanner stopped unexpectedly."));
    pending.clear();
    worker?.terminate();
    worker = null;
  };
  return worker;
}

type WithoutId<T> = T extends unknown ? Omit<T, "id"> : never;

function call<T>(req: WithoutId<WorkerRequest>): Promise<T> {
  const id = ++seq;
  return new Promise<T>((resolve, reject) => {
    pending.set(id, { resolve: resolve as (v: unknown) => void, reject });
    // The photo is copied (not transferred) so the caller can reprocess it after a retake of corners.
    getWorker().postMessage({ ...req, id } as WorkerRequest);
  });
}

export function detect(photo: Rgba): Promise<{ quad: Quad; confident: boolean }> {
  return call({ type: "detect", photo });
}

export function process(photo: Rgba, quad: Quad, quarterTurns: 0 | 1 | 2 | 3): Promise<ProcessedPage> {
  return call({ type: "process", photo, quad, quarterTurns });
}

// iOS Safari caps total canvas memory; every canvas here is shrunk to 0×0 as soon
// as it's done so a multi-page session doesn't hit the cap.
function context(canvas: OffscreenCanvas): OffscreenCanvasRenderingContext2D {
  const c = canvas.getContext("2d");
  if (!c) throw new ScanError("too-large", "This device ran out of memory for images. Try fewer pages at a time.");
  return c;
}

function release(canvas: OffscreenCanvas): void {
  canvas.width = 0;
  canvas.height = 0;
}

function toCanvas(page: Rgba): OffscreenCanvas {
  const canvas = new OffscreenCanvas(page.w, page.h);
  context(canvas).putImageData(new ImageData(new Uint8ClampedArray(page.data), page.w, page.h), 0, 0);
  return canvas;
}

export async function encodeJpeg(page: Rgba, quality = 0.8): Promise<Uint8Array> {
  const canvas = toCanvas(page);
  try {
    const blob = await canvas.convertToBlob({ type: "image/jpeg", quality });
    return new Uint8Array(await blob.arrayBuffer());
  } finally {
    release(canvas);
  }
}

/** Small JPEG for on-screen preview (long edge `edge` px). Returns an object URL. */
export async function previewUrl(page: Rgba, edge = 900): Promise<string> {
  const scale = edge / Math.max(page.w, page.h);
  const big = toCanvas(page);
  const small = new OffscreenCanvas(Math.round(page.w * scale), Math.round(page.h * scale));
  try {
    context(small).drawImage(big, 0, 0, small.width, small.height);
    const blob = await small.convertToBlob({ type: "image/jpeg", quality: 0.8 });
    return URL.createObjectURL(blob);
  } finally {
    release(big);
    release(small);
  }
}
