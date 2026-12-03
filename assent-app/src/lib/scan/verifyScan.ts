// Verify-page check for scanned documents: does the manifest embedded in the
// dropped PDF hash to the scan_commitment the chain recorded? Type-only import
// of assemble, so the Verify entry chunk doesn't pull in pdf-lib.

import type { AssentChainResponse } from "../etch";
import { sha256 } from "../hash";
import type { ScanManifest } from "./assemble";

export type ScanCheck =
  | { kind: "none" }
  | { kind: "mismatch" }
  | { kind: "match"; pages: number; photos: number; emptyHighlights: number };

export async function checkScanManifest(
  chain: AssentChainResponse,
  read: { manifest: ScanManifest; manifestBytes: Uint8Array } | null,
): Promise<ScanCheck> {
  const first = chain.events[0];
  if (!first || first.event_type !== "scanned") return { kind: "none" };
  if (!read || !first.scan_commitment) return { kind: "mismatch" };
  if ((await sha256(read.manifestBytes)) !== first.scan_commitment) return { kind: "mismatch" };
  return {
    kind: "match",
    pages: read.manifest.page_count,
    photos: read.manifest.photos.length,
    emptyHighlights: read.manifest.checks.reduce((n, c) => n + c.empty_highlights, 0),
  };
}
