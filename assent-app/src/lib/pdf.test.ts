import { describe, expect, it } from "vitest";
import { PDFDocument, PDFName, StandardFonts } from "pdf-lib";
import {
  TEXT_FIELD_EMPTY_WIDTH_PT,
  computeStampLayout,
  fitTextBox,
  flattenSignedPdf,
  generateVerifyQrDataUrl,
  measureHelvetica,
  type FlattenArgs,
} from "./pdf";

async function blankPdf(pages = 1): Promise<Uint8Array> {
  const doc = await PDFDocument.create();
  for (let i = 0; i < pages; i++) doc.addPage([612, 792]);
  return doc.save();
}

async function pdfWithTextField(name: string): Promise<Uint8Array> {
  const doc = await PDFDocument.create();
  const page = doc.addPage([612, 792]);
  doc.getForm().createTextField(name).addToPage(page, { x: 72, y: 600, width: 200, height: 20 });
  return doc.save();
}

const baseArgs = async (overrides: Partial<FlattenArgs> = {}): Promise<FlattenArgs> => ({
  originalBytes: await blankPdf(2),
  signatures: [],
  textFields: [],
  documentId: "doc-123",
  verifyUrl: "https://assent.to/verify/doc-123",
  signerLabel: "Ann Lee",
  stamp: null,
  ...overrides,
});

const imageCount = async (bytes: Uint8Array, pageIndex: number) => {
  const page = (await PDFDocument.load(bytes)).getPages()[pageIndex];
  const xobjects = page.node.Resources()?.lookup(PDFName.of("XObject"));
  return xobjects && "keys" in xobjects ? (xobjects as { keys(): unknown[] }).keys().length : 0;
};

describe("flattenSignedPdf", () => {
  it("marks the PDF as an Assent document and keeps its pages", async () => {
    const out = await flattenSignedPdf(await baseArgs());
    const doc = await PDFDocument.load(out, { updateMetadata: false });
    expect(doc.getPageCount()).toBe(2);
    expect(doc.getSubject()).toBe("etch-assent:doc-123");
    expect(doc.getKeywords()).toContain("document:doc-123");
    expect(doc.getProducer()).toBe("Etch Assent");
  });

  it("draws a signature image on its own page only", async () => {
    const png = await generateVerifyQrDataUrl("x");
    const out = await flattenSignedPdf(
      await baseArgs({ signatures: [{ location: { page: 2, x: 72, y: 600, width: 150, height: 50 }, png }] }),
    );
    expect(await imageCount(out, 0)).toBe(0);
    expect(await imageCount(out, 1)).toBe(1);
  });

  it("refuses a signature or stamp on a page the PDF does not have", async () => {
    const png = await generateVerifyQrDataUrl("x");
    await expect(
      flattenSignedPdf(await baseArgs({ signatures: [{ location: { page: 3, x: 0, y: 0, width: 10, height: 10 }, png }] })),
    ).rejects.toThrow(/page 3 out of range/);
    await expect(
      flattenSignedPdf(await baseArgs({ stamp: { page: 0, x: 0, y: 0, width: 200, height: 68 } })),
    ).rejects.toThrow(/stamp page 0 out of range/);
  });

  it("adds the verification stamp's QR code when asked, and nothing without it", async () => {
    const stamp = { page: 2, x: 388, y: 700, width: 200, height: 68 };
    expect(await imageCount(await flattenSignedPdf(await baseArgs({ stamp })), 1)).toBe(1);
    expect(await imageCount(await flattenSignedPdf(await baseArgs()), 1)).toBe(0);
  });

  it("skips empty text fields and draws filled ones", async () => {
    const field = { id: "t", page: 1, x: 72, y: 100, width: 120, height: 16, fontSize: 12 };
    const withBlank = await flattenSignedPdf(await baseArgs({ textFields: [{ ...field, value: "   " }] }));
    const without = await flattenSignedPdf(await baseArgs());
    const filled = await flattenSignedPdf(await baseArgs({ textFields: [{ ...field, value: "Ann Lee" }] }));
    const contentLength = async (b: Uint8Array) =>
      (await PDFDocument.load(b)).getPages()[0].node.Contents()?.toString().length ?? 0;
    expect(await contentLength(withBlank)).toBe(await contentLength(without));
    expect(await contentLength(filled)).toBeGreaterThan(await contentLength(without));
  });

  it("removes the original widget of a form field Assent drew, and keeps the others", async () => {
    const original = await pdfWithTextField("name");
    const kept = await flattenSignedPdf(await baseArgs({ originalBytes: original }));
    expect((await PDFDocument.load(kept)).getPages()[0].node.Annots()?.size() ?? 0).toBe(1);
    const stripped = await flattenSignedPdf(await baseArgs({ originalBytes: original, acroNames: ["name"] }));
    expect((await PDFDocument.load(stripped)).getPages()[0].node.Annots()?.size() ?? 0).toBe(0);
  });

});

describe("text field sizing", () => {
  it("measures with the same Helvetica metrics pdf-lib embeds", async () => {
    const font = await (await PDFDocument.create()).embedFont(StandardFonts.Helvetica);
    expect(measureHelvetica("Printed name", 12)).toBeCloseTo(font.widthOfTextAtSize("Printed name", 12));
  });

  it("gives empty text the empty width and grows with the text", () => {
    expect(fitTextBox("", 12, 1, 1).width).toBe(TEXT_FIELD_EMPTY_WIDTH_PT);
    expect(fitTextBox("  ", 12, 1, 1, 80).width).toBe(80);
    const short = fitTextBox("Ann", 12, 1, 1).width;
    expect(fitTextBox("Ann Lee-Whitaker", 12, 1, 1).width).toBeGreaterThan(short);
    expect(short).toBeGreaterThan(measureHelvetica("Ann", 12));
  });
});

describe("computeStampLayout", () => {
  it("keeps the QR inside the box and leaves room for text", () => {
    for (const [w, h] of [[200, 68], [90, 200], [400, 300], [60, 20]]) {
      const l = computeStampLayout(w, h);
      expect(l.qrSize).toBeGreaterThanOrEqual(20);
      expect(l.qrSize).toBeLessThanOrEqual(100);
      expect(l.textLeft).toBe(l.qrLeft + l.qrSize + 8);
      expect(l.textMaxChars).toBeGreaterThanOrEqual(6);
      expect(l.detailTop2).toBeGreaterThan(l.detailTop1);
    }
    // A narrow, tall box: the QR is capped by the width (90 - padding - text room), not the height.
    expect(computeStampLayout(90, 200).qrSize).toBe(24);
  });

  it("scales the text with the box height", () => {
    expect(computeStampLayout(400, 136).titleSize).toBeGreaterThan(computeStampLayout(400, 68).titleSize);
  });
});
