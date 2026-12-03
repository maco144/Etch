# Assent Paper Intake (B1) — Design

Date: 2026-12-03 · Status: draft for Alex's approval

## Intent

Agencies still send people paper forms. People fill them in by pen, photograph them,
and email back crooked, shadowed, highlighter-streaked photos. The agency, handling
hundreds of these, gets hard-to-read pages, missing pages and blank required fields, and
bounces them back, which costs people weeks.

Paper Intake turns phone photos of pen-filled pages into one clean, scan-quality PDF
on the phone, flags obviously blank requested fields while the person still has the
pen, anchors the result on the Etch chain, and hands it to the phone's own Mail app.
Etch never sees the document, not even encrypted.

**Who it is for.** Designed for agencies in general, not any one agency or form. The
person filling the form is the convenience user; the agency receiving hundreds is the
power user and the future paying customer. B1 is the free, zero-buy-in version: it
works on any paper form, with no agency setup, and puts clean submissions in agency
inboxes. Agency-side features (their own form templates, an encrypted drop box, a
queue, notifications) are B2 and out of scope.

Proven by hand on 2026-12-03 on three real government-form photos (one cut off by the
frame, one landscape with perspective and curl): OpenCV, ~1 s CPU and ~330 MB RAM per
20 MP page on a desktop, no AI in the pipeline.

## Goals

1. Open a link, photograph 1–N pages, get one clean multi-page PDF (US Letter, 300 dpi,
   colour ink on white paper; portrait or landscape per page).
2. Cleaning: page straightened, lighting flattened, yellow highlighter removed, pen ink
   (any colour, and pencil) and printed grey bands kept.
3. Highlight check: where the agency highlighted something to fill in and nothing was
   written there, warn before sending. Needs no template.
4. The final PDF is anchored on the chain and carries the QR verify stamp in a blank
   area.
5. Send via the phone's share sheet (Web Share API with files) into the person's own mail
   app. Fallback: download.
6. Works on a mid-range Android phone and an iPhone, mobile Safari/Chrome.

## Non-goals

- Form-specific templates and the per-field required check (B2: the agency supplies its
  own blank PDF; see "Later").
- Filling a blank form on screen from a photo.
- Encrypted upload, agency inbox, Resend email, accounts, recipient addresses.
- AI consistency review ("$500/wk but paid twice a month"). Later, opt-in.
- OCR of handwritten values.

## Anti-goals (failure even if it works)

- Any photo or PDF bytes reaching an Etch server. Only hashes and event metadata go up.
- Cleaning that changes what the person wrote. Only global geometry/tone operations;
  the one local operation is removing isolated specks with no ink nearby.
- Blocking the send on a check. Warnings only; sending is always possible.
- Anything on the public chain that reveals what kind of form it was or how checks went.
- Our UI showing any recipient address (a recipient shown on our domain next to a
  form asking for identity and income details is a phishing kit with our name on it).
- Agency branding in the UI or any suggestion an agency endorses it.

## Constraints

- Lives in `assent-app` (React + Vite + Tailwind, PDF.js, pdf-lib). Routes via
  `lib/routing.ts` (`basePrefix`, `pathFor`); never hardcode paths. New route
  `/scan` (and `/assent/scan`).
- Built bundle in `site/assent/` is committed; source and bundle ship as two commits.
- Heavy dependencies lazy-loaded like `Sign`; Home and Verify must not pay for them.
- `etch/assent_api.py` chain invariants unchanged (strict `event_index`, parent hashes,
  32 events/doc, 32 KB payloads). Every chain write persists `payload_json`.
- Photos may be 12–50 MP; phone memory is tight.

## Approaches considered

| | A. Agency inbox tool | **B. Submit link (picked)** | C. Intake email address |
|---|---|---|---|
| Flow | Caseworker drags inbox photos into a batch page | Person scans on phone, sends clean PDF | People email a forwarding address; server cleans |
| Catches errors at source | No | **Yes** | No |
| Etch sees documents | No | No | **Yes, breaks the E2EE promise** |

C rejected. A deferred (good sales demo, reuses this engine). Within B:
**B1, own mail via share sheet (picked)**, no agency buy-in, Etch stores only hashes;
B2, encrypted drop box + notifications + agency queue + templates, the paid tier later.

## Decided by Alex

- Agencies are the power user; the person filling the form is the convenience user.
- Agencies receive these by email today.
- B before A; B1 before B2.
- Generic: designed for agencies in general, not a specific agency or form.

## Design

### User flow

```
assent.to/scan
  → "Take a photo of page 1"      [camera / file picker]
  → detected page edges shown, corners draggable → Confirm
  → cleaned preview  (+ highlight-check warnings)
  → "Add another page" | "Done"
  → review: reorder / delete / retake pages, warnings listed
  → Finalize: build PDF, place stamp, anchor on chain
  → Send (share sheet) | Download
  → receipt: verify link, "Save original photos"
```

```
┌──────────────────────────────┐
│  Page 3 of 3        [retake] │
│ ┌──────────────────────────┐ │
│ │  cleaned page preview    │ │
│ │  ▢ outlined: highlighted │ │
│ │    spot, nothing written │ │
│ └──────────────────────────┘ │
│ ⚠ 1 highlighted spot looks   │
│   empty                      │
│ [ Fill it on paper & retake ]│
│ [ It's fine, continue ]      │
└──────────────────────────────┘
```

### Engine (in-browser, Web Worker)

Derived from the prototype scripts in
`docs/superpowers/specs/2026-12-03-paper-intake-prototype/`.

1. **Page geometry.** Downscale to ≤ 1000 px for detection: Otsu threshold → close →
   largest contour → convex hull → 4-point polygon. Always show the corners for
   confirmation; the user drags them when detection is wrong (two of three prototype
   photos needed hand-set corners: one page ran off the frame, one curled). Warp to
   Letter portrait or landscape by the quad's aspect, at 300 dpi.
2. **Tone.** Per-channel lighting estimate: max-filter on a 1/8 downscale with a kernel
   larger than typical grey form bands (~120 px at 300 dpi), blur, upsample, divide.
   Remove highlighter by hue: pixels in the yellow/fluorescent band with high value
   and saturation become paper; every other mark keeps its colour. Luminance curve from
   the prototype, `clip((v-90)/(222-90))^2.1`, with the floor tuned so light pencil
   survives. Paper forced to pure white.
   *(The prototype used the red channel only, which also erases red/pink pen; don't.)*
3. **Specks.** Remove connected components < 120 px with no other ink within 40 px.
4. **Output.** Colour image per page → pdf-lib, 300 dpi. Target < 1 MB per page.

OpenCV.js (WASM, ~9 MB) loaded lazily on `/scan` only, run in a Web Worker.

### Highlight check (template-free)

Agencies mark what they want filled with highlighter (all three prototype photos did).
Before removing the highlighter, keep its mask: connected yellow regions above a size
floor, each a "requested spot". For each spot, look for ink in its box expanded upward
and sideways (people write above or across a highlighted line). No ink → warning, spot
outlined on the preview. This is a heuristic: no highlighter means no check, and the
copy says "looks empty", never "required". The detected spots are not stored anywhere
except the local manifest.

### Verify stamp placement

The stamp must never cover print or handwriting. Find the largest all-white rectangle
on the last page (on the cleaned image) that fits the stamp at its default size; place
it there, with no opaque background beyond the stamp's own box. If none fits, offer the
existing `Sign` stamp UX (drag, resize, remove), defaulting to the bottom margin. No extra
receipt page: the agency sees exactly the pages scanned.

### Chain records

One Assent document per submission, via the existing `/v1/assent/stamp`, namespace
`assent/public`:

- `event_index 0`: new event type **`scanned`**. `document_hash` = SHA-256 of the clean
  PDF before the stamp. New optional field **`scan_commitment`** = SHA-256 of the scan
  manifest (source photo hashes, page count, engine version, highlight-check results).
- `event_index 1`: `finalized`. `document_hash` = stamped PDF; `parent_hash` = the
  `scanned` hash.

The manifest lives in the PDF's metadata, not on the chain. Whoever holds the PDF can
check it against `scan_commitment`; nobody else learns anything about the form.

Server changes: add `scanned` to `VALID_EVENT_TYPES`; allow it at index 0 under the same
rule as `uploaded`/`created`; add `scan_commitment` (optional, 64-hex) to `AssentEvent`
(Pydantic drops unknown fields, so it must be modelled); persist through `payload_json`.
Verify page: render `scanned` as "Scanned from photos on <date>"; when the PDF is dropped
in, check the embedded manifest against the commitment and show it locally.

### Sending

- `navigator.canShare({files})` → `navigator.share({files:[pdf], title, text})`, `text`
  carrying the verify link. The person picks Mail and types the agency's address as they
  would today.
- Otherwise: Download.
- Filename: `Scanned form - <YYYY-MM-DD>.pdf`.

### Original photos

Receipt screen offers "Save original photos" (one zip). Without them, the photo hashes
in the manifest can't be checked later, and in a dispute about whether cleaning changed
something the original is the answer. Offered, not forced; never uploaded.

## Later (B2, not this build)

- **Agency templates from the agency's own PDF.** Agencies hold the digital originals of
  their forms. They drop the blank PDF into an agency setup page; Assent's existing
  `detectFields.ts` (already tuned on real government forms) proposes the fields; they
  tick which are required. Photos are then registered to that form (ORB + homography),
  which also fixes cut-off and curled pages, and each required field is checked for ink.
- Agency links with recipient address (from a reviewed agency registry, never a free
  URL parameter), encrypted drop box, Resend notification, agency queue.
- Opt-in AI consistency review.

## Fixtures

- Prototype scripts: `docs/superpowers/specs/2026-12-03-paper-intake-prototype/`.
- Three 2026-12-03 source photos, held by Alex outside the repo (personal details; never
  committed). Add more varied photos (other forms, red pen, pencil, no highlighter, dim
  light) before tuning.

## Left to the builder

- Thresholds: highlighter hue band, ink detection, highlight-spot size floor and search
  box, speck size, whitespace-rectangle search.
- Full OpenCV.js vs a slim custom build; worker message structure; component breakdown
  and state machine (follow `Sign.tsx` conventions); memory strategy for many pages on
  low-end phones.
- Copy and visual design within Assent's existing style.
