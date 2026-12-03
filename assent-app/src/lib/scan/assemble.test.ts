import { describe, expect, it } from "vitest";
import jpeg from "jpeg-js";
import { PDFDocument } from "pdf-lib";
import { flattenSignedPdf } from "../pdf";
import { sha256 } from "../hash";
import { EtchApiError, type AssentEventPayload, type AssentReceipt } from "../etch";
import { buildScanPdf, FinalizeError, finalizeErrorMessage, finalizeScan, readScanManifest, type ScanManifest } from "./assemble";

function tinyJpeg(w: number, h: number): Uint8Array {
  const data = Buffer.alloc(w * h * 4, 255);
  return new Uint8Array(jpeg.encode({ data, width: w, height: h }, 80).data);
}

const manifest: ScanManifest = {
  schema: "etch.scan-manifest/1",
  engine: "paper-intake/1",
  page_count: 2,
  photos: [{ sha256: "a".repeat(64) }, { sha256: "b".repeat(64) }],
  checks: [
    { page: 1, empty_highlights: 0 },
    { page: 2, empty_highlights: 1 },
  ],
};

const pages = [
  { jpeg: tinyJpeg(26, 33), orientation: "portrait" as const },
  { jpeg: tinyJpeg(33, 26), orientation: "landscape" as const },
];

function fakeStamp(log: AssentEventPayload[], failFirst = false) {
  return async (p: AssentEventPayload): Promise<AssentReceipt> => {
    log.push(p);
    if (failFirst && log.length === 1) throw new Error("429 Rate limit");
    return { id: `rec_${log.length}`, ...p } as unknown as AssentReceipt;
  };
}

describe("buildScanPdf", () => {
  it("makes one Letter page per image in the right orientation", async () => {
    const { bytes } = await buildScanPdf(pages, manifest);
    const doc = await PDFDocument.load(bytes);
    const sizes = doc.getPages().map((p) => p.getSize());
    expect(sizes).toEqual([
      { width: 612, height: 792 },
      { width: 792, height: 612 },
    ]);
  });

  it("round-trips the attached manifest byte for byte", async () => {
    const { bytes, manifestBytes } = await buildScanPdf(pages, manifest);
    const read = await readScanManifest(bytes);
    expect(read).not.toBeNull();
    expect(read!.manifest).toEqual(manifest);
    expect(Array.from(read!.manifestBytes)).toEqual(Array.from(manifestBytes));
  });

  it("keeps the manifest through the verify-stamp flatten", async () => {
    const { bytes } = await buildScanPdf(pages, manifest);
    const stamped = await flattenSignedPdf({
      originalBytes: bytes, signatures: [], textFields: [], documentId: "doc_x",
      verifyUrl: "https://assent.to/verify/doc_x", signerLabel: "Scanned from paper",
      stamp: { page: 2, x: 500, y: 500, width: 220, height: 68 },
    });
    expect((await readScanManifest(stamped))?.manifest).toEqual(manifest);
  });

  it("finds no manifest in an ordinary PDF", async () => {
    const doc = await PDFDocument.create();
    doc.addPage();
    expect(await readScanManifest(await doc.save())).toBeNull();
  });
});

describe("finalizeScan", () => {
  it("records scanned then finalized, chained, with the manifest commitment", async () => {
    const log: AssentEventPayload[] = [];
    const res = await finalizeScan({
      pages, manifest, stamp: { page: 2, x: 500, y: 500, width: 220, height: 68 },
      origin: "https://assent.to", stampFn: fakeStamp(log),
    });
    expect(log.map((e) => e.event_type)).toEqual(["scanned", "finalized"]);
    expect(log[0].event_index).toBe(0);
    expect(log[0].parent_hash).toBeNull();
    expect(log[1].event_index).toBe(1);
    expect(log[1].parent_hash).toBe(log[0].document_hash);
    expect(log[1].document_hash).toBe(await sha256(res.finalBytes));
    const read = await readScanManifest(res.finalBytes);
    expect(log[0].scan_commitment).toBe(await sha256(read!.manifestBytes));
    expect(res.finalReceiptId).toBe("rec_2");
    expect(log.every((e) => e.document_id === res.documentId)).toBe(true);
  });

  it("resumes after the finalized write fails, without opening a second document", async () => {
    const log: AssentEventPayload[] = [];
    let calls = 0;
    const flaky = async (p: AssentEventPayload): Promise<AssentReceipt> => {
      calls++;
      if (calls === 2) throw new TypeError("Failed to fetch");
      log.push(p);
      return { id: `rec_${calls}`, ...p } as unknown as AssentReceipt;
    };
    const err = await finalizeScan({ pages, manifest, stamp: null, origin: "https://assent.to", stampFn: flaky }).catch(
      (e) => e,
    );
    expect(err).toBeInstanceOf(FinalizeError);
    expect(err.progress).toBeDefined();
    const res = await finalizeScan({
      pages, manifest, stamp: null, origin: "https://assent.to", stampFn: flaky, progress: err.progress,
    });
    expect(log.map((e) => e.event_type)).toEqual(["scanned", "finalized"]);
    expect(new Set(log.map((e) => e.document_id)).size).toBe(1);
    expect(res.documentId).toBe(log[0].document_id);
  });

  it("explains a rate limit and being offline in plain words", () => {
    expect(finalizeErrorMessage(new EtchApiError("Rate limit: max 30 new documents per IP per hour", 429))).toMatch(
      /an hour/,
    );
    expect(finalizeErrorMessage(new TypeError("Failed to fetch"))).toMatch(/connection/);
    expect(finalizeErrorMessage(new Error("boom"))).toMatch(/pages are still here/);
  });

  it("rejects without going further when the chain write fails", async () => {
    const log: AssentEventPayload[] = [];
    await expect(
      finalizeScan({ pages, manifest, stamp: null, origin: "https://assent.to", stampFn: fakeStamp(log, true) }),
    ).rejects.toThrow("429");
    expect(log).toHaveLength(1);
  });
});
