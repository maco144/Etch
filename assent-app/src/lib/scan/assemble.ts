// Turn cleaned pages into the PDF the agency receives, attach the scan
// manifest inside it, and anchor it on the chain (scanned → finalized).

import { PDFArray, PDFDict, PDFDocument, PDFName, PDFRawStream, PDFStream, decodePDFRawStream } from "pdf-lib";
import { EtchApiError, stampEvent, type AssentEventPayload, type AssentReceipt, type FieldLocation } from "../etch";
import { newDocumentId, sha256 } from "../hash";
import { flattenSignedPdf } from "../pdf";
import { verifyPath } from "../routing";

export const MANIFEST_NAME = "scan-manifest.json";
export const ENGINE_VERSION = "paper-intake/1";

export interface ScanManifest {
  schema: "etch.scan-manifest/1";
  engine: string;
  page_count: number;
  photos: { sha256: string }[];
  checks: { page: number; empty_highlights: number }[];
}

export interface ScanPage {
  jpeg: Uint8Array;
  orientation: "portrait" | "landscape";
}

export async function buildScanPdf(
  pages: ScanPage[],
  manifest: ScanManifest,
): Promise<{ bytes: Uint8Array; manifestBytes: Uint8Array }> {
  const doc = await PDFDocument.create();
  for (const p of pages) {
    const [w, h] = p.orientation === "portrait" ? [612, 792] : [792, 612];
    const page = doc.addPage([w, h]);
    const img = await doc.embedJpg(p.jpeg);
    page.drawImage(img, { x: 0, y: 0, width: w, height: h });
  }
  const manifestBytes = new TextEncoder().encode(JSON.stringify(manifest));
  await doc.attach(manifestBytes, MANIFEST_NAME, {
    mimeType: "application/json",
    description: "Etch Assent scan manifest",
  });
  doc.setProducer("Etch Assent");
  return { bytes: await doc.save(), manifestBytes };
}

export async function readScanManifest(
  pdf: Uint8Array,
): Promise<{ manifest: ScanManifest; manifestBytes: Uint8Array } | null> {
  const doc = await PDFDocument.load(pdf);
  const names = doc.catalog.lookupMaybe(PDFName.of("Names"), PDFDict);
  const files = names?.lookupMaybe(PDFName.of("EmbeddedFiles"), PDFDict);
  const arr = files?.lookupMaybe(PDFName.of("Names"), PDFArray);
  if (!arr) return null;
  for (let i = 0; i + 1 < arr.size(); i += 2) {
    const spec = arr.lookup(i + 1, PDFDict);
    const name = spec.get(PDFName.of("UF")) ?? spec.get(PDFName.of("F"));
    const nameStr = name && "decodeText" in name ? (name as { decodeText(): string }).decodeText() : "";
    if (nameStr !== MANIFEST_NAME) continue;
    const ef = spec.lookupMaybe(PDFName.of("EF"), PDFDict);
    const stream = ef?.lookup(PDFName.of("F"));
    if (!(stream instanceof PDFStream)) return null;
    const manifestBytes =
      stream instanceof PDFRawStream ? decodePDFRawStream(stream).decode() : stream.getContents();
    try {
      const manifest = JSON.parse(new TextDecoder().decode(manifestBytes)) as ScanManifest;
      if (manifest?.schema !== "etch.scan-manifest/1") return null;
      return { manifest, manifestBytes };
    } catch {
      return null;
    }
  }
  return null;
}

/** What survives a failed finalize: once `scanned` is on the chain, a retry only sends `finalized`. */
export interface FinalizeProgress {
  documentId: string;
  bytes: Uint8Array;
  scannedHash: string;
}

export class FinalizeError extends Error {
  cause: unknown;
  progress?: FinalizeProgress;
  constructor(cause: unknown, progress?: FinalizeProgress) {
    super(cause instanceof Error ? cause.message : String(cause));
    this.name = "FinalizeError";
    this.cause = cause;
    this.progress = progress;
  }
}

export function finalizeErrorMessage(err: unknown): string {
  const cause = err instanceof FinalizeError ? err.cause : err;
  if (cause instanceof EtchApiError && cause.status === 429) {
    return "Too many forms have been sent from this network in the last hour. Your pages are still here; try again in an hour.";
  }
  if (cause instanceof TypeError) {
    return "No connection to the server right now. Your pages are still here; try again once you're back online.";
  }
  return "Couldn't record the fingerprint. Your pages are still here; try again in a moment.";
}

export interface FinalizeArgs {
  pages: ScanPage[];
  manifest: ScanManifest;
  stamp: FieldLocation | null;
  /** window.location.origin in the browser; passed in so this runs in tests too. */
  origin: string;
  stampFn?: (p: AssentEventPayload) => Promise<AssentReceipt>;
  /** From a FinalizeError of an earlier attempt: resume instead of opening a new document. */
  progress?: FinalizeProgress;
}

export async function finalizeScan(
  args: FinalizeArgs,
): Promise<{ documentId: string; finalBytes: Uint8Array; finalReceiptId: string }> {
  const stampFn = args.stampFn ?? stampEvent;
  let progress = args.progress;
  if (!progress) {
    const { bytes, manifestBytes } = await buildScanPdf(args.pages, args.manifest);
    const scannedHash = await sha256(bytes);
    const documentId = newDocumentId();
    try {
      await stampFn({
        kind: "assent.event",
        schema_version: 1,
        document_id: documentId,
        event_type: "scanned",
        event_index: 0,
        document_hash: scannedHash,
        parent_hash: null,
        scan_commitment: await sha256(manifestBytes),
        timestamp: new Date().toISOString(),
      });
    } catch (e) {
      throw new FinalizeError(e);
    }
    progress = { documentId, bytes, scannedHash };
  }
  const { documentId, bytes, scannedHash } = progress;
  const base = { kind: "assent.event", schema_version: 1, document_id: documentId } as const;

  let finalBytes: Uint8Array;
  try {
    finalBytes = await flattenSignedPdf({
      originalBytes: bytes,
      signatures: [],
      textFields: [],
      documentId,
      verifyUrl: `${args.origin}${verifyPath(documentId)}`,
      signerLabel: "Scanned from paper",
      stamp: args.stamp,
    });
  } catch (e) {
    throw new FinalizeError(e, progress);
  }

  let final: AssentReceipt;
  try {
    final = await stampFn({
      ...base,
      event_type: "finalized",
      event_index: 1,
      document_hash: await sha256(finalBytes),
      parent_hash: scannedHash,
      timestamp: new Date().toISOString(),
    });
  } catch (e) {
    throw new FinalizeError(e, progress);
  }
  return { documentId, finalBytes, finalReceiptId: final.id };
}
