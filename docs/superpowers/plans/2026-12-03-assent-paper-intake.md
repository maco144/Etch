# Assent Paper Intake (B1) Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** A `/scan` route in Assent that turns phone photos of pen-filled paper forms into one clean, chain-anchored PDF, entirely in the browser, and hands it to the phone's share sheet.

**Architecture:** A pure-TypeScript image engine (`assent-app/src/lib/scan/`) runs in a Web Worker: page-quad detection → perspective warp → lighting flatten + highlighter removal → speck removal → highlight check. Pages are JPEG-encoded, assembled with pdf-lib, the manifest attached inside the PDF, then anchored with two Assent events (`scanned` → `finalized`) and stamped with the existing `flattenSignedPdf`. Backend change is small: a new event type and a `scan_commitment` field bound into the chain payload.

**Tech Stack:** React 18 + Vite + Tailwind, pdf-lib, `fflate` (new, ~8 KB, originals zip), `vitest` (new dev dep), `jpeg-js` (new dev dep, fixture script only); FastAPI + pytest backend.

**Spec:** `docs/superpowers/specs/2026-12-03-assent-paper-intake-design.md`

**Decision beyond the spec (builder's call the spec left open):** no OpenCV.js. Every operation the prototype used (Otsu, box morphology, connected components, 4-point homography, bilinear warp, blur) is a few dozen lines of TS on typed arrays. This avoids a ~9 MB WASM download on phones and makes the engine unit-testable in Node. Page corners come from the extreme-point rule the prototypes used (min/max of x+y and x−y over the largest bright component), not from contour approximation.

## Global Constraints

- No photo or PDF bytes are ever sent to a server. Network calls from `/scan` are only `POST /v1/assent/stamp`.
- Output pages: US Letter, 300 dpi: portrait 2550×3300 px / 612×792 pt, landscape 3300×2550 px / 792×612 pt.
- Cleaning is global geometry/tone only; the one local operation is removing connected components < 120 px with no other ink within 40 px.
- Tone curve on luminance: `255 * clip((L - 90) / (222 - 90), 0, 1) ** 2.1`. Paper is forced to pure white.
- Highlighter removed by hue, never by dropping a channel; every non-highlighter mark keeps its colour.
- Checks warn, never block. Copy says "looks empty", never "required".
- No recipient address is shown anywhere. No agency branding.
- Nothing on the public chain reveals the form type or check results: only `document_hash` and `scan_commitment`.
- `scan_commitment` = SHA-256 hex of the exact `scan-manifest.json` bytes attached to the PDF.
- Heavy code lazy-loaded: `/scan` via `React.lazy`, like `Sign`. `Home` and `Verify` must not statically import `lib/scan/*` or pdf-lib.
- Routes via `lib/routing.ts`; never hardcode `/assent`.
- Source and the rebuilt `site/assent/` bundle ship as two separate commits.
- Ruff line-length 120; `ruff check etch/ tests/` clean. `npm run build` clean (it runs `tsc --noEmit`).
- The three 2026-12-03 source photos are never committed; the fixture script reads them from a path given at run time.

## Review Focus

1. **Page photographed sideways** (portrait form shot in landscape): the user expects one tap to rotate, not a sideways page in the PDF. Pinned in Task 3 (`rotateQuad`) and Task 7 (rotate button).
2. **Page running off the frame or curled** (2 of 3 real photos): detection must still return an in-bounds quad and the corner editor must always be shown, never a silent bad warp. Pinned in Task 3 (`detectPageQuad` border-touching test).
3. **Photo the browser can't decode** (HEIC in Chrome/Android, a PDF picked by mistake): expect a plain message and a retry, not a dead spinner. Pinned in Task 6 (`ScanError("unreadable")`).
4. **Stamp request fails** (offline, 429 rate limit): the person keeps their pages and can retry; nothing is lost. Pinned in Task 6 (`finalizeScan` failure test).
5. **No Web Share with files** (desktop browsers, Firefox): download is offered instead. Pinned in Task 6 (`chooseSendMethod`).

---

### Task 1: Backend: `scanned` event and `scan_commitment`

**Files:**
- Modify: `etch/assent_api.py` (`VALID_EVENT_TYPES` ~L77, `AssentEvent` ~L152, `AssentReceipt` ~L166, `stamp_event` payload ~L339, both `AssentReceipt(` constructors ~L238 and ~L385)
- Test: `tests/test_assent_api.py`

**Interfaces:**
- Produces: `event_type="scanned"` accepted only at `event_index == 0`; `AssentEvent.scan_commitment: str | None` (64 hex, validated with `_validate_hex`); receipts and chain responses return `scan_commitment` when set; chain payload carries `"scan_commitment"` only when present (existing payloads byte-identical otherwise).

- [ ] **Step 1: Write failing tests** in `class TestStamp`:

```python
async def test_accepts_scanned_opener_with_commitment(self, http):
    c = _sha("manifest")
    res = await http.post("/v1/assent/stamp", json=_event(event_type="scanned", scan_commitment=c))
    assert res.status_code == 200
    assert res.json()["scan_commitment"] == c
    chain = (await http.get("/v1/assent/chain/doc_abc123")).json()
    assert chain["events"][0]["scan_commitment"] == c

async def test_scanned_only_at_index_zero(self, http):
    await http.post("/v1/assent/stamp", json=_event())
    res = await http.post("/v1/assent/stamp", json=_event(
        event_type="scanned", event_index=1, parent_hash=_sha("pdf-v0"), document_hash=_sha("x")))
    assert res.status_code == 422

async def test_rejects_bad_scan_commitment(self, http):
    res = await http.post("/v1/assent/stamp", json=_event(event_type="scanned", scan_commitment="nothex"))
    assert res.status_code == 422

async def test_commitment_is_bound_into_chain_payload(self, http):
    c = _sha("manifest")
    rec = (await http.post("/v1/assent/stamp", json=_event(event_type="scanned", scan_commitment=c))).json()
    proof = (await http.get(f"/v1/assent/records/{rec['id']}/proof")).json()
    assert json.loads(proof["payload_json"])["scan_commitment"] == c

async def test_payload_unchanged_without_commitment(self, http):
    rec = (await http.post("/v1/assent/stamp", json=_event())).json()
    proof = (await http.get(f"/v1/assent/records/{rec['id']}/proof")).json()
    assert "scan_commitment" not in json.loads(proof["payload_json"])
```

- [ ] **Step 2: Run** `pytest tests/test_assent_api.py -k "scanned or commitment" -v`. Expected: FAIL (422 on `scanned`, missing key).
- [ ] **Step 3: Implement.** Add `"scanned"` to `VALID_EVENT_TYPES` with a comment (opener for paper intake, like `uploaded`); reject `scanned` at `event_index > 0` with 422 `"scanned must be the first event"`; add `scan_commitment: str | None = Field(None, description=...)` to `AssentEvent` and `AssentReceipt`; validate when present; add `payload["scan_commitment"]` only when set; both receipt constructors pass it through (the stored-record one reads it from `metadata_json["event"]`).
- [ ] **Step 4: Run** `pytest tests/test_assent_api.py -v && ruff check etch/ tests/`. Expected: all pass, ruff clean.
- [ ] **Step 5: Commit** `feat(assent): scanned opener event with chain-bound scan_commitment`.

---

### Task 2: Frontend test harness + raster primitives

**Files:**
- Modify: `assent-app/package.json` (devDeps `vitest`, script `"test": "vitest run"`), `assent-app/vite.config.ts` (add `test: { environment: "node", include: ["src/**/*.test.ts"] }`)
- Create: `assent-app/src/lib/scan/raster.ts`, `assent-app/src/lib/scan/raster.test.ts`

**Interfaces:**
- Produces (all in `raster.ts`):
  - `interface Gray { w: number; h: number; data: Uint8ClampedArray }` (1 byte/px)
  - `interface Rgba { w: number; h: number; data: Uint8ClampedArray }` (ImageData layout)
  - `toGray(img: Rgba): Gray` (luma 0.299/0.587/0.114)
  - `resizeArea(img: Gray, w: number, h: number): Gray` and `resizeRgba(img: Rgba, w: number, h: number): Rgba` (box/area average down, bilinear up)
  - `otsu(img: Gray): number`
  - `dilate(img: Gray, k: number): Gray`, `erode(img: Gray, k: number): Gray` (separable square max/min, k odd)
  - `boxBlur(img: Float32Array, w: number, h: number, r: number): Float32Array` (3 passes ≈ gaussian)
  - `components(mask: Uint8Array, w: number, h: number): { labels: Int32Array; stats: { area: number; x: number; y: number; w: number; h: number }[] }` (8-connected, label 0 = background, `stats[0]` unused)

- [ ] **Step 1: Write failing tests** (`raster.test.ts`): `otsu` of a half-40/half-220 image returns a value in (40, 220); `dilate` of a single white pixel with k=5 gives a 5×5 white square; `erode(dilate(x))` restores a 20×20 square; `components` on two separated blobs returns 2 stats with correct areas; `resizeArea` of a 4×4 checkerboard to 2×2 gives all ~127.
- [ ] **Step 2: Run** `cd assent-app && npm install && npm test`. Expected: FAIL (module missing).
- [ ] **Step 3: Implement** `raster.ts` to the signatures above. Allocation-conscious: reuse typed arrays, no per-pixel objects.
- [ ] **Step 4: Run** `npm test && npm run lint`. Expected: PASS, tsc clean.
- [ ] **Step 5: Commit** `test(assent): vitest harness and scan raster primitives`.

---

### Task 3: Page geometry: detect, order, rotate, warp

**Files:**
- Create: `assent-app/src/lib/scan/geometry.ts`, `geometry.test.ts`

**Interfaces:**
- Consumes: Task 2 `Gray`, `Rgba`, `otsu`, `dilate`, `erode`, `components`, `resizeArea`.
- Produces:
  - `type Pt = { x: number; y: number }`; `type Quad = [Pt, Pt, Pt, Pt]` (TL, TR, BR, BL in source-pixel coords)
  - `detectPageQuad(img: Rgba): { quad: Quad; confident: boolean }`: on a ≤1000 px downscale: Otsu → close (k=15) → largest component → extreme points (the prototypes' rule: TL=argmin(x+y), BR=argmax(x+y), TR=argmin(y−x), BL=argmax(y−x)) → scale back. `confident=false` when the component touches the image border on any side or covers < 25% of the image. Fallback when no component: the full image rectangle with `confident=false`.
  - `orderQuad(pts: Pt[]): Quad` (same rule; used after the user drags corners)
  - `rotateQuad(q: Quad, quarterTurns: 1 | 2 | 3): Quad` (relabels corners so the output is rotated 90°·n clockwise)
  - `pageSizeFor(q: Quad): { orientation: "portrait" | "landscape"; w: 2550 | 3300; h: 3300 | 2550 }` (by average edge lengths)
  - `homography(src: Quad, dst: Quad): Float64Array` (3×3, solve the 8×8 system)
  - `warp(img: Rgba, q: Quad, w: number, h: number): Rgba` (inverse-map, bilinear, white outside source)

- [ ] **Step 1: Write failing tests:** synthetic 1200×1600 dark image with a white quad at known corners (tilted ~5°): `detectPageQuad` corners within 1.5% of the image diagonal, `confident=true`; same quad shifted so its right edge is cut off by the image border: returns a quad whose points are all inside the image and `confident=false`; `rotateQuad(q,1)` then `pageSizeFor` flips portrait→landscape; `homography` maps each src corner to dst within 0.01 px; `warp` of a white quad on black yields an output whose 10-px border mean > 250.
- [ ] **Step 2: Run** `npm test -- geometry`. Expected: FAIL.
- [ ] **Step 3: Implement** to the interface.
- [ ] **Step 4: Run** `npm test && npm run lint`. Expected: PASS.
- [ ] **Step 5: Commit** `feat(assent): scan page detection and perspective warp`.

---

### Task 4: Tone: flatten lighting, remove highlighter, keep ink colour

**Files:**
- Create: `assent-app/src/lib/scan/tone.ts`, `tone.test.ts`

**Interfaces:**
- Consumes: Task 2 primitives.
- Produces: `cleanTone(page: Rgba): { image: Rgba; highlight: Uint8Array }`, where `highlight` is the highlighter mask (1 = highlighter, page-sized) captured *before* it is whitened.

Algorithm (not determined by the tests, so pinned here):
1. Per channel c: background `bg_c` = downscale ×1/8 → `dilate` k=17 → `boxBlur` r=6 → upscale. `f_c = clip(src_c / (bg_c + 1) * 255)`.
2. Highlighter: HSV of `f`; hue in [40°, 75°], saturation ≥ 0.25, value ≥ 0.6 → mask=1, pixel → white.
3. Luminance `L` of `f`; `L' = 255 * clip((L-90)/132, 0, 1) ** 2.1`; darkness `d = 1 - L'/255`.
4. `out_c = clip(L' + 1.5 * d * (f_c - L))` (keeps hue in proportion to how dark the mark is; paper with `L' = 255` and `d = 0` becomes pure white).

- [ ] **Step 1: Write failing tests** on a synthetic 400×400 page with a left→right lighting gradient (paper 200→245), carrying: a black stroke, a grey band (L≈185, 60 px tall), a blue stroke (rgb 40,50,160), a red stroke (rgb 180,30,30), a pencil stroke (L≈170), and a yellow highlighter bar (rgb 240,235,90) with a blue stroke across it. Assert:
  - paper pixels at both ends of the gradient == 255,255,255
  - black stroke L < 40
  - grey band stays visible: 120 < L < 230
  - blue stroke: b > r + 40 and L < 140
  - **red stroke survives:** r > b + 40 and L < 170
  - pencil stroke L < 200
  - highlighter-only pixels → 255 and `highlight` mask = 1 there
  - blue-over-highlighter pixels: L < 150
- [ ] **Step 2: Run** `npm test -- tone`. Expected: FAIL.
- [ ] **Step 3: Implement** `cleanTone`.
- [ ] **Step 4: Run** `npm test && npm run lint`. Expected: PASS.
- [ ] **Step 5: Commit** `feat(assent): scan tone cleanup that keeps every ink colour`.

---

### Task 5: Specks, highlight check, stamp spot

**Files:**
- Create: `assent-app/src/lib/scan/checks.ts`, `checks.test.ts`

**Interfaces:**
- Consumes: Task 2 `components`, Task 4 output shape.
- Produces:
  - `removeSpecks(img: Rgba): Rgba`: ink = L < 160; components with area < 120 and no other ink pixel in their bbox ±40 px → white.
  - `type Box = { x: number; y: number; w: number; h: number }` (page px)
  - `emptyHighlights(img: Rgba, highlight: Uint8Array): Box[]`: close the mask (k=15); spots = components with area ≥ 1500 and w ≥ 60; search box = spot bbox extended up by `h + 40`, sides by 10, **not** down (printed labels sit under the line); empty if dark pixels (L < 140) are < 0.4% of the search box. Returns the empty spots' bboxes.
  - `findStampSpot(img: Rgba, page: number): FieldLocation | null` (`FieldLocation` from `lib/etch.ts`, in PDF points, y from top): stamp 220×68 pt (917×283 px); integral image of non-white (L < 235); scan in 25 px steps with a 40 px page margin, preferring the lowest, then the rightmost position whose window sum is 0; `null` if none.

- [ ] **Step 1: Write failing tests:** an isolated 5×5 dot is removed and a 5×5 dot 20 px from a stroke is kept; a highlight bar with nothing written → 1 box; the same bar with a stroke 30 px above it → 0 boxes; the same bar with printed text 30 px *below* it → still 1 box; no highlight mask → `[]`; a page blank in its lower half → stamp spot in the lower half, inside margins, `page` echoed back as passed; a fully inked page → `null`.
- [ ] **Step 2: Run** `npm test -- checks`. Expected: FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** `npm test && npm run lint`. Expected: PASS.
- [ ] **Step 5: Commit** `feat(assent): scan speck removal, highlight check, stamp placement`.

---

### Task 6: Pipeline, worker, PDF assembly, finalize, send

**Files:**
- Create: `assent-app/src/lib/scan/pipeline.ts` (pure, testable), `worker.ts` (Web Worker wrapper), `client.ts` (main-thread API), `assemble.ts` (PDF + manifest + finalize), `send.ts`, tests `pipeline.test.ts`, `assemble.test.ts`, `send.test.ts`
- Create: `assent-app/scripts/scan-fixtures.ts` (+ devDep `jpeg-js`; script `"scan:fixtures": "vite-node scripts/scan-fixtures.ts"`, or `tsx`, builder's pick)
- Modify: `assent-app/src/lib/etch.ts` (`AssentEventType` adds `"scanned"`; `AssentEventPayload` and `AssentReceipt` gain `scan_commitment?: string | null`), `package.json` (dep `fflate`)

**Interfaces:**
- Consumes: Tasks 3–5; `flattenSignedPdf` / `FieldLocation` from `lib/pdf.ts`; `stampEvent` from `lib/etch.ts`; `sha256`, `newDocumentId` from `lib/hash.ts`; `verifyPath` from `lib/routing.ts`.
- Produces:
  - `pipeline.ts`: `processPage(photo: Rgba, quad: Quad, quarterTurns: 0|1|2|3): { page: Rgba; orientation; emptyHighlights: Box[]; stampSpot: FieldLocation | null }`. Downscales the photo to ≤ 3300 px long edge first.
  - `client.ts`: `class ScanError extends Error { code: "unreadable" | "too-large" | "worker" }`; `decodePhoto(file: File): Promise<Rgba>` (`createImageBitmap(file, { imageOrientation: "from-image" })` → OffscreenCanvas; any failure → `ScanError("unreadable")`); `detect(photo: Rgba)`, `process(...)` proxying to the worker; `encodeJpeg(page: Rgba, quality = 0.85): Promise<Uint8Array>`. The session keeps only JPEG bytes + a small preview per page, never full RGBA.
  - `assemble.ts`:
    - `interface ScanManifest { schema: "etch.scan-manifest/1"; engine: string; page_count: number; photos: { sha256: string }[]; checks: { page: number; empty_highlights: number }[] }`
    - `buildScanPdf(pages: { jpeg: Uint8Array; orientation: "portrait" | "landscape" }[], manifest: ScanManifest): Promise<{ bytes: Uint8Array; manifestBytes: Uint8Array }>`: one full-bleed page per JPEG at Letter size; manifest attached as `scan-manifest.json` (`application/json`) via `pdfDoc.attach`.
    - `readScanManifest(pdf: Uint8Array): Promise<{ manifest: ScanManifest; manifestBytes: Uint8Array } | null>`
    - `finalizeScan(args: { pages; manifest; stamp: FieldLocation | null; stampFn?: typeof stampEvent }): Promise<{ documentId: string; finalBytes: Uint8Array; finalReceiptId: string }>`: build → `sha256` → `scanned` (index 0, `scan_commitment = sha256(manifestBytes)`) → `flattenSignedPdf({ originalBytes, signatures: [], textFields: [], documentId, verifyUrl: origin + verifyPath(documentId), signerLabel: "Scanned from paper", stamp })` → `finalized` (index 1, parent = scanned hash). On a stamp failure, throws with the built bytes kept by the caller; never partially clears state.
  - `send.ts`: `chooseSendMethod(nav: Pick<Navigator, "canShare"> | undefined, file: File): "share" | "download"`; `zipOriginals(photos: { name: string; bytes: Uint8Array }[]): Uint8Array` (fflate `zipSync`, level 0); filename `Scanned form - YYYY-MM-DD.pdf`.

- [ ] **Step 1: Write failing tests:**
  - `pipeline.test.ts`: a synthetic tilted page photo → `processPage` output is 2550×3300, corners white, with the drawn stroke present; `quarterTurns: 1` on a portrait page gives 3300×2550.
  - `assemble.test.ts`: `buildScanPdf` with one portrait and one landscape tiny JPEG → 2 pages sized 612×792 and 792×612; `readScanManifest` round-trips the manifest and `manifestBytes` equal the attached bytes; the manifest survives `flattenSignedPdf`; `finalizeScan` with a fake `stampFn` sends `scanned` then `finalized` with `parent_hash` equal to the first `document_hash` and `scan_commitment == sha256(manifestBytes)`; with a `stampFn` that rejects on the first call → `finalizeScan` rejects and the fake was called once.
  - `send.test.ts`: `chooseSendMethod(undefined, f) === "download"`; `canShare` returning false → `"download"`; true → `"share"`; `zipOriginals` output starts with `PK`.
- [ ] **Step 2: Run** `npm test`. Expected: FAIL.
- [ ] **Step 3: Implement** the modules. `worker.ts` uses `new Worker(new URL("./worker.ts", import.meta.url), { type: "module" })` from `client.ts`; transfer `ArrayBuffer`s, don't copy.
- [ ] **Step 4: Implement `scripts/scan-fixtures.ts`:** `npm run scan:fixtures -- <photo.jpg>... --out <dir>` decodes with jpeg-js, runs `detectPageQuad` + `processPage`, and writes cleaned PNG/JPEG plus a JSON line per photo (quad, confident, empty highlight count, stamp spot). Run it on Alex's three photos (paths from him, outside the repo) and compare by eye against `/home/alex/ELRC-forms-Roche.pdf`. Tune thresholds only inside the ranges the spec leaves to the builder, and record the final values in code comments.
- [ ] **Step 5: Run** `npm test && npm run lint`. Expected: PASS.
- [ ] **Step 6: Commit** `feat(assent): scan pipeline, worker, PDF assembly and chain finalize`.

---

### Task 7: `/scan` route UI

**Files:**
- Create: `assent-app/src/routes/Scan.tsx`, `assent-app/src/components/CornerEditor.tsx`
- Modify: `assent-app/src/lib/routing.ts` (`pathFor` accepts `"scan"`), `assent-app/src/main.tsx` (lazy `Scan` + routes `/assent/scan` and `/scan`), `assent-app/src/routes/Home.tsx` (a "Scan a paper form" entry)

**Interfaces:**
- Consumes: Task 6 `client.ts`, `assemble.ts`, `send.ts`; existing `StampFieldOverlay` for the manual stamp fallback.
- Produces: the user flow in the spec. State machine `capture → corners → preview → (capture | review) → finalizing → done`, with `error` reachable from `capture` (unreadable photo) and `finalizing` (stamp failure, retry keeps pages).

Fixed UI decisions:
- Capture: `<input type="file" accept="image/*" capture="environment">` (no getUserMedia; works without a camera permission prompt and lets people pick an existing photo).
- Corner editor: always shown after capture, four draggable handles (pointer events, touch-sized ≥ 44 px), "Rotate" button (`rotateQuad`), "Use whole photo". When `confident=false`, a one-line hint: "Drag the corners to the edges of the page."
- Preview: cleaned page; each empty highlight outlined; warning copy exactly: "{n} highlighted spot(s) look empty", buttons "Retake this page" and "It's fine, continue".
- Review: thumbnails with move up/down, delete, retake; warnings listed per page.
- Done screen: a Send button when `chooseSendMethod` gives `"share"` (`navigator.share({ files: [file], title, text: verifyUrl })`), a Download button always; "Save original photos" (zip); verify link; one line "Only a fingerprint of this PDF was recorded. The PDF and photos never left this device."
- Stamp: `findStampSpot` on the last page; if `null`, show `StampFieldOverlay` on the last page to place it (default bottom margin) or remove it.

- [ ] **Step 1: Implement** the route and component to the decisions above, following `Sign.tsx` conventions (Tailwind tokens, error banners).
- [ ] **Step 2: Run** `npm run lint && npm run build`. Expected: clean. Then confirm the lazy split: `grep -l "cleanTone" ../site/assent/assets/*.js` lists only a chunk that is not the entry chunk.
- [ ] **Step 3: Manual check** with `npm run dev` plus a local API on :8100 (desktop and a phone on the LAN): scan Alex's three photos, rotate one, drag corners on the cut-off one, finalize, share/download, check each page is < 1 MB in the PDF; open the verify link and confirm `scanned` → `finalized`.
- [ ] **Step 4: Commit** `feat(assent): /scan route for paper forms`.

---

### Task 8: Verify page shows scans and checks the manifest

**Files:**
- Modify: `assent-app/src/components/VerifyChain.tsx` (label for `scanned`: "Scanned from photos"), `assent-app/src/routes/Verify.tsx`

**Interfaces:**
- Consumes: `readScanManifest`, `sha256` (dynamic `import("../lib/scan/assemble")` inside the drop handler only, so Verify's entry chunk does not pull in pdf-lib).

- [ ] **Step 1: Implement:** when the chain's first event is `scanned` and the person drops the PDF, read the manifest, hash `manifestBytes`, and compare with that event's `scan_commitment`. On a match show "Scan details match the chain: {page_count} pages from {photos.length} photos, {n} highlighted spots flagged empty"; on a mismatch, "Scan details don't match the chain record"; no manifest → nothing extra.
- [ ] **Step 2: Run** `npm run lint && npm run build`; confirm `assemble` code is absent from the Verify/entry chunk (same grep technique as Task 7).
- [ ] **Step 3: Manual check:** drop the Task 7 output PDF on `/verify/<id>` → match line shown; drop a PDF from the normal Sign flow → no scan line.
- [ ] **Step 4: Commit** `feat(assent): verify page reads scan manifests`.

---

### Task 9: Docs and the deployed bundle

**Files:**
- Modify: `docs/ETCH_ASSENT_SPEC.md` (shipped table row; new flow section "V1b: Paper intake — *as built*"; `scanned` in the `event_type` list with a field note; `scan_commitment` field note), `CHANGELOG.md` (Unreleased: Added), `assent-app/README.md` (routes table `/scan`; `npm test`), `PROJECT_INDEX.md` (`lib/scan/`)
- Rebuild: `site/assent/`

- [ ] **Step 1: Update the docs** to match what shipped (link the design doc).
- [ ] **Step 2: Run** `pytest && ruff check etch/ tests/ && (cd assent-app && npm test && npm run build)`. Expected: all green.
- [ ] **Step 3: Commit docs + source** `docs(assent): paper intake`, then **commit the bundle separately** `chore(assent): rebuild deployed bundle`.
- [ ] **Step 4:** Deploy per the rising redeploy steps in memory (`project_rising_deploy_state`), then repeat the Task 7 manual check against production on a real phone.
