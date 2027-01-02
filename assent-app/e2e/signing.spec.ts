import { expect, test, type Page } from "@playwright/test";
import { readFile } from "fs/promises";
import { PDFDocument, StandardFonts } from "pdf-lib";

// Drop → sign → finalize → verify, for both ways in: signing your own PDF from the
// home page, and signing one somebody sent you by link. Then the sent link is opened
// again after it was signed, which must show the finished document, not a new session.

async function onePagePdf(title: string): Promise<Buffer> {
  const doc = await PDFDocument.create();
  const page = doc.addPage([612, 792]);
  page.drawText(title, { x: 72, y: 700, size: 18, font: await doc.embedFont(StandardFonts.Helvetica) });
  return Buffer.from(await doc.save());
}

// Every page runs behind the production Content-Security-Policy (playwright.config.ts);
// anything it blocks fails the test, in the page or in its workers.
let blocked: string[] = [];
test.beforeEach(({ page }) => {
  blocked = [];
  const watch = (m: { type(): string; text(): string }) => {
    if (m.type() === "error" && /Content Security Policy/i.test(m.text())) blocked.push(m.text());
  };
  page.on("console", watch);
  page.on("worker", (w) => w.on("console", watch));
});
test.afterEach(() => expect(blocked).toEqual([]));

test("the pages are served with the Content-Security-Policy", async ({ page }) => {
  const res = await page.goto("/assent");
  expect(process.env.ASSENT_CSP).toContain("script-src 'self'");
  expect(res!.headers()["content-security-policy"]).toBe(process.env.ASSENT_CSP);
});

const pdfFile = async (name: string) => ({ name, mimeType: "application/pdf", buffer: await onePagePdf(name) });

/** Place one signature field, draw a stroke, and finish. Returns the signed PDF bytes. */
async function signAndFinish(page: Page): Promise<Buffer> {
  const canvas = page.locator("canvas").first();
  await expect(canvas).toBeVisible();
  const box = (await canvas.boundingBox())!;
  await canvas.click({ position: { x: box.width * 0.2, y: box.height * 0.5 } });
  await page.getByRole("button", { name: "Draw", exact: true }).click();

  const pad = page.getByRole("dialog", { name: "Draw your signature" }).locator("canvas");
  const p = (await pad.boundingBox())!;
  await page.mouse.move(p.x + 20, p.y + p.height / 2);
  await page.mouse.down();
  await page.mouse.move(p.x + p.width / 2, p.y + 20, { steps: 8 });
  await page.mouse.move(p.x + p.width - 20, p.y + p.height / 2, { steps: 8 });
  await page.mouse.up();
  await page.getByRole("button", { name: "Use this signature" }).click();
  await expect(page.locator(".chip-success", { hasText: "Signed" })).toBeVisible();

  await page.getByRole("button", { name: "Review & Finish" }).click();
  const download = page.waitForEvent("download");
  await page.getByRole("button", { name: "Finish & Publish" }).click();
  const file = await download;
  await expect(page.getByText("Your signed PDF downloaded automatically.")).toBeVisible();
  return readFile((await file.path())!);
}

async function expectVerified(page: Page, signed: Buffer) {
  await page.goto("/verify");
  await page.locator('input[type="file"]').setInputFiles({ name: "signed.pdf", mimeType: "application/pdf", buffer: signed });
  await expect(page.getByText("Document verified")).toBeVisible();
}

test("self-sign: drop on the home page, sign, finalize, verify", async ({ page }) => {
  await page.goto("/assent");
  await page.locator('input[type="file"]').setInputFiles(await pdfFile("self.pdf"));
  await expect(page).toHaveURL(/\/assent\/sign\?p=/);

  const signed = await signAndFinish(page);
  await page.getByRole("link", { name: "View verify page" }).click();
  await expect(page).toHaveURL(/\/verify\//);
  await expect(page.getByText("Document verified")).toBeVisible();

  await expectVerified(page, signed);
  // The untouched original was never finalized, so it must not verify as signed.
  await page.goto("/verify");
  await page.locator('input[type="file"]').setInputFiles(await pdfFile("self.pdf"));
  await expect(page.getByText("Document verified")).toHaveCount(0);
});

test("send-to-sign: upload, sign from the link, verify, reopen the old link", async ({ page }) => {
  await page.goto("/send");
  await page.locator('input[type="file"]').setInputFiles(await pdfFile("sent.pdf"));
  await expect(page.getByText("Ready to share")).toBeVisible();
  const link = (await page.locator(".select-all").textContent())!.trim();
  expect(link).toMatch(/\/sign\/[^#]+#.*key=/);

  await page.goto(link);
  const signed = await signAndFinish(page);
  await expectVerified(page, signed);

  // The same /sign link, opened after signing: the finished, signed copy, with nothing to sign.
  await page.goto("/");
  await page.goto(link);
  await expect(page.getByText("This document is already signed. You are looking at the signed copy.")).toBeVisible();
  await expect(page.getByRole("button", { name: "Review & Finish" })).toHaveCount(0);
});
