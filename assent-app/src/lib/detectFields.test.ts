// Real flat government forms, run through detection in Node. The fixtures are
// the blank public PA DHS forms; nothing on them is personal.
import { readFileSync } from "node:fs";
import * as pdfjs from "pdfjs-dist";
import { describe, expect, it } from "vitest";
import { detectFields, type DetectedField } from "./detectFields";

pdfjs.GlobalWorkerOptions.workerSrc = new URL("../../node_modules/pdfjs-dist/build/pdf.worker.mjs", import.meta.url).href;

async function detect(name: string): Promise<DetectedField[]> {
  const data = new Uint8Array(readFileSync(new URL(`./__fixtures__/${name}`, import.meta.url)));
  const doc = await pdfjs.getDocument({ data }).promise;
  return (await detectFields(doc as never)).fields;
}

const near = (a: number, b: number, tol = 4) => Math.abs(a - b) <= tol;

describe("PA DHS Self-Employment Schedule of Care (X____ blanks over captions)", () => {
  it("reads 'X____ / Parent/Caretaker Signature' as the signature, not a text blank labelled 'x'", async () => {
    const fields = await detect("pa-dhs-self-employment-schedule-of-care-2025-11.pdf");
    const sigs = fields.filter((f) => f.kind === "signature");
    expect(sigs).toHaveLength(1);
    expect(sigs[0].label).toBe("parent/caretaker signature");
    expect(near(sigs[0].x, 94) && near(sigs[0].y + sigs[0].height, 678)).toBe(true);
    expect(fields.some((f) => f.label === "x")).toBe(false);
  });

  it("reads the 'X____ / Date' blank beside it as a date", async () => {
    const fields = await detect("pa-dhs-self-employment-schedule-of-care-2025-11.pdf");
    const date = fields.find((f) => f.kind === "text" && f.hint === "date");
    expect(date).toBeDefined();
    expect(near(date!.x, 426)).toBe(true);
  });
});

describe("PA DHS CD 338 (Type3 text with no Unicode map)", () => {
  it("finds the signature and date lines by shape", async () => {
    const fields = await detect("pa-dhs-cd338-self-employment-income-2019-07.pdf");
    const sigs = fields.filter((f) => f.kind === "signature");
    expect(sigs).toHaveLength(1);
    expect(near(sigs[0].x, 67) && near(sigs[0].width, 368) && near(sigs[0].y + sigs[0].height, 698)).toBe(true);
    // Room to sign: up to the paragraph above, not squashed onto the X glyph.
    expect(sigs[0].height).toBeGreaterThanOrEqual(24);
    const dates = fields.filter((f) => f.kind === "text" && f.hint === "date");
    expect(dates).toHaveLength(1);
    expect(near(dates[0].x, 457)).toBe(true);
  });

  it("guesses nothing from the unreadable grid rules", async () => {
    const fields = await detect("pa-dhs-cd338-self-employment-income-2019-07.pdf");
    const kinds = fields.map((f) => f.kind);
    // 14 drawn checkboxes + the signature block, and nothing invented from garbage labels.
    expect(kinds.filter((k) => k === "checkbox")).toHaveLength(14);
    expect(kinds.filter((k) => k === "text")).toHaveLength(1);
  });
});
