// Getting the finished PDF off the phone: share sheet when files can be shared,
// download otherwise. Nothing here talks to a server.

import { zipSync } from "fflate";

export function chooseSendMethod(nav: Pick<Navigator, "canShare"> | undefined, file: File): "share" | "download" {
  if (!nav || typeof nav.canShare !== "function") return "download";
  try {
    return nav.canShare({ files: [file] }) ? "share" : "download";
  } catch {
    return "download";
  }
}

export function zipOriginals(photos: { name: string; bytes: Uint8Array }[]): Uint8Array {
  const entries: Record<string, [Uint8Array, { level: 0 }]> = {};
  for (const p of photos) entries[p.name] = [p.bytes, { level: 0 }];
  return zipSync(entries);
}

export function scanFilename(date: Date): string {
  const pad = (n: number) => String(n).padStart(2, "0");
  return `Scanned form - ${date.getFullYear()}-${pad(date.getMonth() + 1)}-${pad(date.getDate())}.pdf`;
}
