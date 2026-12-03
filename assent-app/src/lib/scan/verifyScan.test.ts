import { describe, expect, it } from "vitest";
import type { AssentChainResponse } from "../etch";
import { sha256 } from "../hash";
import type { ScanManifest } from "./assemble";
import { checkScanManifest } from "./verifyScan";

const manifest: ScanManifest = {
  schema: "etch.scan-manifest/1",
  engine: "paper-intake/1",
  page_count: 3,
  photos: [{ sha256: "a".repeat(64) }, { sha256: "b".repeat(64) }, { sha256: "c".repeat(64) }],
  checks: [
    { page: 1, empty_highlights: 0 },
    { page: 2, empty_highlights: 2 },
    { page: 3, empty_highlights: 1 },
  ],
};
const manifestBytes = new TextEncoder().encode(JSON.stringify(manifest));

function chain(firstType: string, commitment?: string): AssentChainResponse {
  return {
    object: "assent.chain", document_id: "doc_x", namespace: "assent/public", event_count: 1, chain_intact: true,
    events: [{ event_type: firstType, scan_commitment: commitment ?? null } as AssentChainResponse["events"][0]],
  };
}

describe("checkScanManifest", () => {
  it("matches when the embedded manifest hashes to the chain's commitment", async () => {
    const res = await checkScanManifest(chain("scanned", await sha256(manifestBytes)), { manifest, manifestBytes });
    expect(res).toEqual({ kind: "match", pages: 3, photos: 3, emptyHighlights: 3 });
  });

  it("reports a mismatch when the manifest was changed", async () => {
    const res = await checkScanManifest(chain("scanned", "f".repeat(64)), { manifest, manifestBytes });
    expect(res.kind).toBe("mismatch");
  });

  it("reports a mismatch when a scanned chain's PDF carries no manifest", async () => {
    const res = await checkScanManifest(chain("scanned", "f".repeat(64)), null);
    expect(res.kind).toBe("mismatch");
  });

  it("says nothing for documents that were not scanned", async () => {
    expect((await checkScanManifest(chain("created"), null)).kind).toBe("none");
    expect((await checkScanManifest(chain("created"), { manifest, manifestBytes })).kind).toBe("none");
  });
});
