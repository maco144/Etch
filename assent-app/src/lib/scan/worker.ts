// Web Worker: keeps page detection and cleanup off the main thread.

import { detectPageQuad, type Quad } from "./geometry";
import { processPage } from "./pipeline";
import type { Rgba } from "./raster";

export type WorkerRequest =
  | { id: number; type: "detect"; photo: Rgba }
  | { id: number; type: "process"; photo: Rgba; quad: Quad; quarterTurns: 0 | 1 | 2 | 3 };

export type WorkerResponse =
  | { id: number; ok: true; result: unknown }
  | { id: number; ok: false; error: string };

const ctx = self as unknown as {
  onmessage: ((e: MessageEvent<WorkerRequest>) => void) | null;
  postMessage(msg: WorkerResponse, transfer?: Transferable[]): void;
};

ctx.onmessage = (e) => {
  const msg = e.data;
  try {
    if (msg.type === "detect") {
      ctx.postMessage({ id: msg.id, ok: true, result: detectPageQuad(msg.photo) });
    } else {
      const res = processPage(msg.photo, msg.quad, msg.quarterTurns);
      ctx.postMessage({ id: msg.id, ok: true, result: res }, [res.page.data.buffer]);
    }
  } catch (err) {
    ctx.postMessage({ id: msg.id, ok: false, error: err instanceof Error ? err.message : String(err) });
  }
};
