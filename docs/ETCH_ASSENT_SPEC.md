# Etch Assent — Product Spec

**Status:** V1 shipped, V2 shipped through send-to-sign; V3 not started
**Owner:** Alex
**Created:** 2026-04-21
**Updated:** 2026-09-08
**Location:** `~/etch/` (this repo)

> **Reading this document.** Sections marked *as built* describe shipped
> behavior and are authoritative — the code is the reference, this is the
> explanation. Sections marked *planned* are forward-looking and may not match
> what exists. V3 is entirely planned.

## Overview

Etch Assent is a client-side PDF signing web application powered by Etch's existing System of Records API (`/v1/records`). It records an act of assent (agreement) with cryptographic provenance, without ever uploading the document to a vendor's servers.

It is a **feature of Etch**, not a standalone product, but it is also served at a consumer-friendly domain (`assent.to`) to capture discovery traffic that would bounce off Etch's API-focused positioning.

### What is shipped (as built)

| Capability | State | Where |
|---|---|---|
| Self-sign (drop → place → sign → download) | **Shipped** | `assent-app/src/routes/Sign.tsx` |
| Drawn signatures | **Shipped** | `lib/signatures.ts` |
| Passkey / WebAuthn signatures | **Shipped** | `lib/signatures.ts` |
| Optional text fields (printed name, date) | **Shipped** | `components/TextFieldOverlay.tsx` |
| Checkbox / radio fields | **Shipped** | `components/CheckboxFieldOverlay.tsx` |
| Field detection (AcroForm import + flat-PDF heuristics, in-browser) | **Shipped** | `lib/detectFields.ts` |
| Anonymous provenance chain | **Shipped** | `etch/assent_api.py` |
| Public verify page | **Shipped** | `routes/Verify.tsx`, `components/VerifyChain.tsx` |
| Send-to-sign, E2EE ciphertext store | **Shipped** | `etch/assent_docs_api.py`, `routes/Send.tsx` |
| Agent sender: MCP server `etch-assent-mcp` (agent asks a human to sign) | **Shipped** v0.3.0 | `etch/assent_agent.py`, `etch/assent_mcp.py` |
| Capability token gating document replacement | **Shipped** | `assent_docs_api.py` `_check_token` |
| Multiple signature fields + review/finalize gate | **Shipped** | `routes/Sign.tsx` |
| Paper intake: phone photos of a pen-filled form → clean anchored PDF | **Shipped** (unreleased) | `routes/Scan.tsx`, `lib/scan/` |
| Resizable, draggable signature and text fields | **Shipped** | `hooks/useDraggableResizable.ts` |
| Customizable / removable verification stamp | **Shipped** | `components/StampFieldOverlay.tsx` |
| Email notification to counterparty | **Not shipped** — sender copies the link by hand | Resend integration deferred |
| Cloudflare R2 storage | **Not shipped** — local disk, IO narrowed to `_read`/`_write` for the swap | `assent_docs_api.py` |
| Accounts, billing, dashboard, webhooks (V3) | **Not started** | — |

### Positioning

> **Etch Assent — a record of agreement whose hashes anyone can check.**

One-line pitch: *DocuSign, but the PDF never leaves your browser and anyone with the receipt can check that Etch's records agree.*

### Wedge vs. incumbents

| Capability | DocuSign | DocuSeal | **Etch Assent** |
|---|---|---|---|
| Document never uploaded to vendor | No | No | **Yes (E2EE in V2+)** |
| Receipt hashes checkable offline (shows Etch's records agree) | No | No | **Yes (Etch hash chain)** |
| Passkey / WebAuthn signing | No | No | **Yes** |
| Free for individuals | Limited (3/mo) | Yes | **Yes (unlimited self-sign)** |

We do not match full DocuSign/DocuSeal feature breadth (templates, CRM integrations, bulk send). We own a trust-architecture axis neither structurally competes on.

### Distribution

Dual-domain, single app bundle:

- **`etch.locker/assent`** — primary home; trust-architecture framing; B2B / developer / API audience
- **`assent.to`** — consumer-facing; "free simple PDF signer" framing; SEO / PH / word-of-mouth. The name is a complete phrase: `assent.to/sign`

Same static bundle served from both. Marketing copy differs per entry point; core product identical.

---

## User Flows

### V1 — Self-sign (single user, own PDF) — *as built*

1. User visits `etch.locker/assent` (or consumer domain), drops a PDF
2. PDF renders in browser via PDF.js
3. User clicks to place a signature field on a page
4. User clicks Sign → chooses **Draw** or **Passkey**
   - Draw: canvas capture → PNG
   - Passkey: WebAuthn signs a statement naming the document and signer with platform authenticator (Touch ID, Windows Hello, YubiKey)
5. Steps 3–4 repeat for as many signature and text fields as the document needs.
   Every placed field can be dragged and resized before it is filled
6. User reviews the assembled document at the **review** gate, then finalizes
7. All signatures and text are flattened into the PDF via `pdf-lib`
8. Each step emits a record to Etch `/v1/assent/stamp` (parent-linked chain per document)
9. User downloads the signed PDF, carrying a QR verification stamp whose position,
   size, and presence they control
10. Anyone with the PDF visits `etch.locker/verify/{receipt_id}` and sees the full chain

**No account required.** Writes go to the public namespace `assent/public`.

A document finalizes on text fields alone — a signature field is not required.
Blank text fields do not count toward that gate, so a document of empty boxes
cannot finalize as an unchanged copy of itself.

### V1b — Paper intake — *as built*

Design: `docs/superpowers/specs/2026-12-03-assent-paper-intake-design.md`.

1. Person opens `assent.to/scan` and photographs a page (`<input capture="environment">`)
2. A Web Worker finds the page (largest bright region, extreme-point corners); the person
   confirms or drags the four corners, and can rotate
3. The page is warped to Letter at 300 dpi; lighting is flattened per channel; yellow
   highlighter is removed by hue (pen crossing it survives); every other mark keeps its colour
4. Highlighted spots with no writing on or above them are flagged "looks empty" (warning only)
5. Repeat per page; review, reorder, retake, delete
6. The browser builds the PDF, attaches `scan-manifest.json` (photo hashes, page count, check
   results), stamps `scanned` at index 0 with `scan_commitment`, draws the verify stamp in the
   largest blank area of the last page (or where the person places it), and stamps `finalized`
7. Send via the share sheet, or download; original photos can be saved as a zip

Pure TypeScript image engine (no OpenCV), so nothing heavy loads outside `/scan`.
No recipient addresses are shown anywhere in the flow.

### V2 — Send-to-sign (E2EE multi-party) — *as built*

1. Sender drops PDF and places fields for the counterparty
2. Browser generates a random AES-256-GCM key, encrypts the PDF, and uploads the
   ciphertext to `POST /v1/assent/document`, which returns a `document_id` **and a
   write token**
3. Sender stamps an `uploaded` event at index 0, binding themselves to the chain
   before the recipient ever touches the document
4. Sender copies and shares the link:
   `assent.to/sign/{doc_id}#key={b64key}&wt={write_token}`. Both secrets
   ride in the fragment, which browsers never transmit
5. Recipient's browser fetches the ciphertext, decrypts in memory, signs,
   re-encrypts, and `PUT`s it back with `X-Assent-Write-Token`
6. Sender re-opens their own link and downloads through the same E2EE flow

**Still no account required** through V2.

*Planned, not shipped:* email notification. The sender currently copies the link
and delivers it themselves; a Resend integration would replace that step.

Both secrets living in one fragment is deliberate. The alternative — a
server-issued session — would give Etch something to leak. Anyone holding the
link can already decrypt the document, so gating the write on a token carried
the same way costs the recipient nothing and stops a passerby who guesses a
`document_id` from overwriting a document they cannot read.

### V2a — Agent sender (MCP) — *as built*

The V2 flow with an agent in the sender's seat. `pip install "etch-provenance[mcp]"` installs
`etch-assent-mcp`, a stdio MCP server with these tools (plus `list_approvers`, below):

1. `request_signature` turns plain text into a one-page sign-off PDF (or takes an existing PDF),
   encrypts it on the agent's machine, uploads the ciphertext, stamps `uploaded` at index 0, and
   returns the same `sign_url` the browser sender builds. The agent delivers it privately; the key
   and write token are kept only in a 0600 file under `~/.etch/assent/requests/`.
2. `signature_status` reads the public chain and reports `sent`, `opened`, `signing` or `finalized`,
   plus whether the copy the signer opened matches what was sent.
3. `fetch_signed` downloads the returned ciphertext, decrypts it locally, and saves it only if its
   SHA-256 equals the `finalized` hash. It recomputes the inclusion proof, including the payload
   binding, and reports `proof.verified`. It also checks each signature's event against the chain and
   refuses if the signer differs; `signer_on_chain` is false for records that predate `event_sha256`.

The recipient side is unchanged: the signer gets the normal Sign page. The agent's `verify_url`
uses the `rec_` id of the `uploaded` (or `finalized`) event. The Verify page also resolves bare
server-issued document ids, which is what the stamp on a send-to-sign PDF carries.

### V2b — Registered approvers — *as built*

A passkey signature proves a key signed. Registration ties the key to a person, so "someone approved"
becomes "Dana approved". Code: `etch/approvers.py`, `etch/enroll.py`, `assent-app/src/routes/Enroll.tsx`.

1. An admin runs `etch-approvers invite "Dana Ruiz" dana@example.com --org "Acme Glass"`. The invite goes
   into the encrypted document store; the link is `/enroll/{id}#key=…&wt=…`.
2. Dana opens it and makes one passkey, which signs a statement naming the invite, company, name and email.
   The encrypted reply replaces the invite. Dana's screen shows a 12-character code derived from the key.
3. The admin gets the code from Dana in person or on a call they place, and runs
   `etch-approvers confirm {id} {code}`. Only then is the key added to `~/.etch/assent/approvers.json`.
4. `request_signature(approver="dana@example.com")` adds `&approver=…` to the sign link, so the Sign page asks
   for that passkey. `fetch_signed` returns `approved_by`, or raises `NotApproved`.

What counts as approval is decided by `fetch_signed`, never by the link or the Sign page: a valid passkey
signature, by the registered key, with a fingerprint, face or PIN check, over the hash of the document
that was *sent*. The finished PDF is not covered by the passkey, since anyone with the link can produce it.

- **The code is the identity check.** A leaked link used by someone else gives a different code. An admin who
  skips the call, or asks for the code over the channel the link leaked through, loses that protection.
- **Whoever can write `approvers.json` can add an approver.** Keep it on the machine that enforces approvals,
  not where the agents being approved run. The MCP tools can only read it.
- **A passkey works only on the site it was made on.** Register and approve on the same host.
- **Removing or re-registering an approver** voids requests that haven't been fetched yet.
- **Synced passkeys** (iCloud, Google) can be on all of that person's devices. Assent asks for no attestation.
- Nothing about registration is written to Etch's chain. A gateway that needs a record of it writes its own,
  as `examples/plc_approval` does.

### V3 — Accounts + billing — *planned, not started*

- Magic-link auth (reuse Etch API key infra; email-bound key issuance)
- Private Etch namespace per account
- Dashboard (sent / awaiting / completed)
- Stripe billing (Free + Pro $12/mo)
- Webhooks on `document.signed`

---

## Record Schema — *as built*

Every document's audit trail is a chain of Etch records linked by `parent_hash`. Record creation is **the only** interaction with Etch — there is no new data model.

**Namespace:** `assent/public` (V1), `assent/{account_id}` (V3)
**Kind:** `assent.event`

```json
{
  "kind": "assent.event",
  "schema_version": 1,
  "document_id": "doc_2kX9abc...",
  "event_type": "created",
  "document_hash": "sha256:...",
  "parent_hash": "sha256:...",
  "event_index": 0,
  "signer": {
    "method": "webauthn",
    "credential_id": "b64...",
    "passkey": {
      "statement": "{\"type\":\"etch-assent-passkey/2\",\"document_id\":...,\"document_hash\":...,\"name\":...,\"email_hash\":...}",
      "public_key": "b64 SPKI",
      "client_data_json": "b64...",
      "authenticator_data": "b64...",
      "signature": "b64..."
    },
    "email_hash": "hex HMAC-SHA256...",
    "name": "Alice Smith"
  },
  "location": {
    "page": 2,
    "x": 140,
    "y": 680,
    "width": 200,
    "height": 60
  },
  "timestamp": "2026-04-21T14:32:17Z",
  "client_metadata": {
    "user_agent": "...",
    "platform": "macOS"
  }
}
```

### Field notes

- `document_id` — stable across all events on this document; client-generated UUID
- `event_type` ∈ {`uploaded`, `created`, `scanned`, `field_added`, `signed`, `countersigned`, `finalized`}
  - `uploaded` is the send-to-sign opener: the sender stamps it at `event_index` 0
    so the chain records who put the document into circulation, not merely who
    signed it
  - `scanned` is the paper-intake opener, valid only at `event_index` 0. Its
    `document_hash` is the PDF before the verify stamp
  - `finalized` is terminal: once a document has one, the server refuses any further event on it (409)
- `scan_commitment` — `scanned` events only: SHA-256 of the exact `scan-manifest.json` bytes
  attached inside the PDF. Bound into the chain payload. The manifest itself never goes on the
  chain, so the chain doesn't reveal what kind of form it was or how the checks went
- `document_hash` — SHA-256 of the PDF bytes *after* this event; for `created`, this is the original upload hash
- `parent_hash` — `document_hash` of the previous event; `null` only for `created`
- `signer` — present only for `signed` / `countersigned` events
- `location` — present only for `field_added` / `signed` events
- **What the chain commits to.** The leaf's payload carries `event_sha256`, the SHA-256 of the whole
  event except `client_metadata`: signer, event type, position, location and client timestamp. The
  proof returns that text as `event_json`. `client_metadata` holds the signer's user agent, so it is
  left out and no endpoint returns it. Records written before this was added commit only to the PDF
  hash and document id; their proofs return `event_json: null`
- `signer.email_hash` — *as built.* The browser sends `signer.email`; the server
  swaps it for HMAC-SHA256(`ETCH_ASSENT_EMAIL_SALT`, lower-cased trimmed email) before anything is
  stored, and refuses (422) an event that brings its own `email_hash`. With no salt set it refuses
  any event with an email (503). `POST /v1/assent/email-hash` returns the same hash, so the passkey
  statement and a sender checking its approver can name it. The salt is never in the repo: without
  it nobody can test guessed emails against the chain offline. Online guessing is capped at 30 per IP
  per hour, one count shared by `/email-hash` and every stamp that carries an email (its receipt
  returns the hash too). Events stamped before this keep the
  plain `email` and a `/1` statement naming it; they are left as they are, and both still verify
- **What that does not prove.** The signer types their own name and email. The chain proves what was
  entered and that it hasn't changed, not that it was true
- `signer.passkey` — everything needed to check a passkey signature. The device signs SHA-256 of
  `statement`, which names the document id, the PDF hash, the name shown and `email_hash`, so the
  signature can't be moved to another document or name. ES256 and RS256. The server rejects one that
  doesn't verify (422), and `fetch_signed` (`etch/passkey.py`) and the Verify page
  (`lib/passkey.ts`) check it again themselves. It proves the holder of that key signed. It doesn't
  prove who they are, or that the key is in hardware: Assent asks for no attestation, and makes a new
  passkey for each document. Older records hold a bare signature in `attestation` that can't be checked
- `timestamp` — client-provided; Etch server records its own `server_timestamp` independently (trust the later one)

### Chain invariants

Enforced server-side in `stamp_event`, not merely asserted:

- Events on a document are strictly ordered by `event_index`, and a submitted
  `event_index` must equal the count of events already recorded for that
  `document_id`. This rejects gaps, replays, and `document_id` squatting in a
  single indexed lookup
- `event_index == 0` must have no `parent_hash`; every later event must have one
- `parent_hash[N] == document_hash[N-1]` for all N > 0
- `document_hash` and `parent_hash` must be 64-character SHA-256 hex
- At most 32 events per document (`MAX_EVENTS_PER_DOCUMENT`) — a blast-radius
  ceiling on an anonymous endpoint
- Event payloads cap at 32 KB (`MAX_PAYLOAD_BYTES`)
- Events store nothing derived from the client IP; the rate limiter keeps IPs in memory only
- `chain_intact` also requires each stored event to match its `event_sha256`. The Verify page
  recomputes this in the browser for every signature instead of relying on that flag
- Any break in the chain means tampering or a client bug; the verify page flags this

---

## API Integration — *as built*

Assent got its own routers rather than an anonymous hole in `/v1/records`. Open
Decision 2 below was resolved in favour of a separate surface: the authenticated
SoR API stays clean, and every anonymous concern (rate limiting, namespace
pinning, event-index enforcement) lives in one place.

### Event chain — `etch/assent_api.py`

| Call | Purpose |
|---|---|
| `POST /v1/assent/stamp` | Emit one event; returns an `assent.receipt` |
| `GET /v1/assent/chain/{document_id}` | Full chain for a document, with `chain_intact` |
| `GET /v1/assent/records/{record_id}` | A single receipt |
| `GET /v1/assent/records/{record_id}/proof` | Inclusion proof (checks that Etch's records agree) |
| `GET /v1/assent/verify?hash={sha256}` | Find events by document hash (recipient side) |

### Encrypted document store — `etch/assent_docs_api.py`

| Call | Purpose |
|---|---|
| `POST /v1/assent/document` | Upload ciphertext → `{ document_id, size, write_token }` |
| `GET /v1/assent/document/{doc_id}` | Download ciphertext (`application/octet-stream`) |
| `PUT /v1/assent/document/{doc_id}` | Replace with the signed version — requires `X-Assent-Write-Token` |
| `HEAD /v1/assent/document/{doc_id}` | Cheap existence check |

Storage is local disk at `ETCH_ASSENT_DOC_DIR` (default
`/var/etch/assent-documents`). All IO is narrowed to `_read` / `_write`, so
moving to Cloudflare R2 replaces two helpers and changes no HTTP behavior.

*As built:* ciphertext is kept 30 days from upload, then deleted by
`python -m etch.assent_expire`, run daily by `deploy/etch-assent-expire.timer`.
The clock starts at `POST`; putting the signed copy back does not extend it. The
token sidecar goes with the document. The chain, its events and receipts are not
touched, so a signed PDF the parties kept still verifies. After expiry the
document's `GET` returns 404. Encrypted server backups may still hold the
ciphertext for a limited time after that; it stays unreadable without the key
in the link.

`PUT` authorizes *before* reading the body, so a rejected caller never gets to
push 15 MB at the server. It also 404s on a document that does not already exist,
which stops `PUT` being used as a disguised upload that skips the `POST` path.

The write token is returned exactly once, at upload. The server keeps only
`sha256(token)` in a sidecar file next to the ciphertext — a leak of Etch's disk
yields neither the document nor the right to replace it.

### Auth

- **V1 + V2:** Anonymous, namespace pinned to `assent/public`.
  - New documents (an `event_index` 0 event): 30 per IP per hour. This is the
    only per-IP knob that matters: every document is capped at 32 events that
    must arrive in index order, so an IP can only multiply load by starting
    documents.
  - Follow-on events (fields, signatures, finalize, a recipient's events on a
    sender's chain): 600 per IP per hour, a flood guard
  - Uploads: 10 per IP per hour, 15 MB per document (10 MB plaintext plus AES-GCM
    overhead plus room for a signed re-upload that adds a signature image)
  - Document replacement additionally requires the capability token issued at
    upload time
- **V3 (planned):** Standard `Bearer etch_{mode}_sk_{token}` flow, tied to a user
  account, writing to `assent/{account_id}`

---

## Architecture

### Deployment

```
                         Caddy (rising server, etch.locker)
                                       │
        ┌──────────────────────────────┼──────────────────────────────┐
        ▼                              ▼                              ▼
    /  → site/index.html       /assent/* → site/assent/        /v1/* → etch API :8101
    (existing)                 (NEW — built static bundle)     (existing)
```

`assent.to` points to the same server, serves the `site/assent/` bundle at root, and proxies `/v1/*` to the Etch API. Both site blocks live in `deploy/Caddyfile.assent`.

### Codebase layout

```
~/etch/
├── site/
│   ├── index.html            # existing landing (untouched)
│   └── assent/               # NEW — built output
│       ├── index.html
│       └── assets/*
├── assent-app/               # frontend source
│   ├── package.json
│   ├── vite.config.ts        # builds to ../site/assent/
│   ├── tailwind.config.ts
│   ├── index.html
│   └── src/
│       ├── main.tsx
│       ├── App.tsx
│       ├── routes/
│       │   ├── Home.tsx              # drop-a-PDF landing
│       │   ├── Sign.tsx              # signing workflow (place → review → finalize)
│       │   ├── Send.tsx              # send-to-sign: encrypt, upload, build share link
│       │   └── Verify.tsx            # /verify/:id page (rec_ id, doc_ id, or server-issued document id)
│       ├── lib/
│       │   ├── etch.ts               # /v1/assent/* browser client
│       │   ├── pdf.ts                # pdf-lib + PDF.js glue
│       │   ├── detectFields.ts       # AcroForm import + flat-PDF blank detection
│       │   ├── signatures.ts         # draw vs webauthn handlers
│       │   ├── hash.ts               # SHA-256 helpers (WebCrypto)
│       │   ├── crypto.ts             # AES-256-GCM E2EE helpers
│       │   ├── routing.ts            # URL fragment parsing (#key=…&t=…)
│       │   └── handoff.ts            # in-memory PDF handoff, Home → Sign
│       ├── hooks/
│       │   └── useDraggableResizable.ts   # shared drag + resize behavior
│       └── components/
│           ├── PdfViewer.tsx
│           ├── SignatureField.tsx
│           ├── SignaturePad.tsx
│           ├── TextFieldOverlay.tsx
│           ├── CheckboxFieldOverlay.tsx
│           ├── StampFieldOverlay.tsx
│           └── VerifyChain.tsx
├── etch/
│   ├── assent_api.py         # event chain router (anonymous, rate-limited)
│   └── assent_docs_api.py    # E2EE ciphertext store (send-to-sign)
└── docs/
    └── ETCH_ASSENT_SPEC.md   # this document
```

`handoff.ts` stages the dropped PDF in a module-scoped `Map` rather than
`sessionStorage`: round-tripping a 10 MB `Uint8Array` through `JSON.stringify`
costs roughly 60 MB, which is enough to kill the tab on mobile Safari.

### Tech stack

| Concern | Choice | Notes |
|---|---|---|
| Framework | React 18 + Vite + TypeScript | Fully static output, no SSR |
| Routing | react-router-dom | SPA, Caddy handles fallback |
| PDF render | `pdfjs-dist` | Canvas-based |
| PDF edit | `pdf-lib` | Flatten signature images |
| QR codes | `qrcode` | Last-page embed |
| Crypto | WebCrypto + WebAuthn | Native browser APIs |
| Styling | Tailwind CSS | Dark theme matching `site/index.html` |
| Build | Vite → static | Output goes to `../site/assent/` |

### Caddy routing (add to existing config)

```
etch.locker {
    # existing: static root at site/index.html, /v1/* proxied to :8101

    handle /assent/* {
        root * /opt/etch/site
        try_files {path} /assent/index.html
        file_server
    }

    handle /verify/* {
        root * /opt/etch/site
        try_files {path} /assent/index.html
        file_server
    }
}
```

---

## V1 Ship Plan — *shipped 2026-04-21/22*

### Week 1 — Core signing flow

- [x] Scaffold `assent-app/` (Vite + React + TS + Tailwind)
- [x] Vite config builds to `../site/assent/`
- [x] `Home.tsx`: drop-a-PDF landing; copy matches Etch brand voice
- [x] `PdfViewer.tsx`: PDF.js render, page navigation
- [x] `SignatureField.tsx`: click-to-place signature box (single field for V1)
- [x] `SignaturePad.tsx`: HTML5 canvas, mouse + touch, outputs PNG data URL
- [x] `signatures.ts` — WebAuthn flow:
  - Compute SHA-256 of original PDF bytes (`hash.ts`)
  - `navigator.credentials.create({ publicKey: { challenge: hashBytes, ... } })` first time
  - `navigator.credentials.get()` for subsequent signs
  - Store credential ID and the full passkey proof in the record payload
- [x] `pdf.ts`:
  - Flatten signature PNG via `pdf-lib`
  - Embed receipt ID in PDF metadata (`setSubject` or custom keyword)
  - Generate QR code → last page watermark
- [x] `etch.ts`: thin `POST /v1/records` wrapper with chain linkage helpers
- [x] `Verify.tsx` route (`/verify/:id`): fetch chain via `GET /v1/records?document_id=...`, render Stripe-style receipt (see UX notes below)
- [x] Backend: anonymous-write endpoint for `assent/public` with IP rate limiting — shipped as a dedicated router, `POST /v1/assent/stamp`
- [x] Caddy config for `/assent/*` and `/verify/*`

### Week 2 — Polish, error paths, launch

- [x] Error handling: corrupted PDFs, >10MB, password-protected (show message, don't crash)
- [x] Mobile touch signing (iOS Safari, Android Chrome)
- [x] Verify page polish — this is the marketing surface; get it Stripe-receipt-clean
- [x] Landing page copy, OG image, favicon
- [x] Consumer domain DNS + Caddy config — `assent.to`, wired in `deploy/Caddyfile.assent`
- [ ] Soft launch (HN Show, relevant subreddits, Twitter, a few practitioners) — **not done**

### Out of V1 scope

Accounts, send-to-sign, payments, multi-party, templates, text fields, OCR, non-PDF formats, password-protected PDFs, mobile app.

Since shipped: **text fields** (2026-04-22), **send-to-sign** (2026-04-22), and
**multi-party in the mechanical sense** — several independently placed and signed
signature fields per document (2026-07-31). Routing a document between named
parties, with permissions per field, remains out of scope; the `label` on a
signature field is display-only and deliberately carries no routing logic.

---

## V2 Ship Plan — *shipped 2026-04-22/24, except email*

- [ ] Cloudflare R2 bucket provisioned — **deferred**; local disk
      behind `_read`/`_write`, so the swap is two functions
- [x] 30-day document retention — `etch/assent_expire.py`, run daily by
      `deploy/etch-assent-expire.timer`
- [x] `etch/assent_docs_api.py` — ciphertext store (POST/GET/PUT/HEAD)
- [ ] Resend integration for notification emails — **deferred**; sender copies
      the link by hand
- [x] `crypto.ts` — AES-256-GCM encrypt/decrypt, random key generation via WebCrypto
- [x] Send flow UI (field placement for counterparty, share-link + QR generation)
- [x] Sign-link UX (extract fragment key, fetch ciphertext, decrypt, sign, re-encrypt, upload)
- [x] Sender bound to the chain via an `uploaded` event at index 0
- [x] Capability token gating `PUT`, delivered in the link fragment
- [ ] Sender notification on `document.signed` event — **deferred** with email
- [x] Still no accounts

### Shipped after V2 — signing ergonomics (2026-07-31)

- [x] Multiple signature fields per document; placement appends instead of replacing
- [x] Resize and drag-move on signature fields, text fields, and the stamp
      (`hooks/useDraggableResizable.ts`)
- [x] Review/finalize gate between placing and download
- [x] Verification stamp is draggable, resizable, and can be turned off; the rect
      survives a toggle, so switching it off is never destructive
- [x] Stamp shrunk from a full-width banner to a corner badge
- [x] Finalize on text fields alone; blank fields don't count toward the gate

---

## V3 Ship Plan — *not started*

- [ ] Magic-link auth: issue `etch_live_sk_*` keys tied to verified email
- [ ] Dashboard route: list documents in sent / awaiting / completed
- [ ] Namespace scoping: writes go to `assent/{account_id}`
- [ ] Stripe: single product, two prices
  - Free: 5 sends/mo, public namespace, drawn signatures only
  - Pro: $12/mo, unlimited, private namespace, passkey signing, webhooks
- [ ] Webhook delivery with retry on `document.signed`
- [ ] Usage enforcement (in `records_api.py` rate limiter)

---

## UX — Verify Page

This is the single most important screen. Every signed PDF links here. It must feel like a Stripe receipt, not a blockchain explorer.

### Content

```
✓ Document verified

  Hash matches the signed PDF you provided.

Signed by alice@example.com
  via WebAuthn (Touch ID on MacBook Pro)
  on 2026-04-21 at 14:32:17 UTC

Provenance chain (Etch)
  Namespace:  assent/public
  Document:   doc_2kX9abc...
  Events:     4 (created → field_added → signed → finalized)

  [Show full chain ▾]    [Download receipt JSON]    [Verify with Etch CLI]
```

### Non-goals

- Do not show raw chain roots, leaf indexes, or hashes in the default view
- Do not use the word "blockchain"
- Do not require the user to understand cryptography to trust the result

### Anti-tamper flow

If the user uploads a PDF to verify and its hash doesn't match any record's `document_hash`:

```
✗ Not verified

  This document does not match any signature in the Etch chain.
  Either it has been modified after signing, or it was never signed
  with Etch Assent.
```

---

## Legal Positioning

Counsel has not reviewed Assent. Until they have, pages and docs make **no** legal claim:
no e-signature statute, no signature level, no "legally binding", no compliance label.

**What we say instead:**
- The PDF never leaves the browser; Etch sees hashes, event metadata and ciphertext
- Each event goes on Etch's hash chain; changing an old event breaks every root after it
- Anyone with the receipt can check that Etch's records agree, offline and without an API key.
  This does not prove Etch hasn't rewritten its chain: Etch publishes no root outside itself yet
- A passkey signature shows the holder of that key approved this document under this name.
  It doesn't prove who the holder is

`tests/test_claims.py` keeps the statute names out of the repo's pages and docs.

---

## Open Decisions

1. ~~**Consumer domain.**~~ **Resolved: `assent.to`.** It reads as a complete
   English phrase — `assent.to/sign` — so the SPA drops the `/assent/` prefix there
   and serves from root. Both prefixes ship in one bundle:
   `deploy/Caddyfile.assent` carries the site block, `lib/routing.ts` resolves which
   prefix is active. (Registration and DNS state are not verifiable from this repo;
   the serving config assumes the domain resolves to the same host.)

2. ~~**Anonymous V1 writes.** Add a new endpoint or extend `records_api.py`?~~
   **Resolved:** dedicated router. `POST /v1/assent/stamp` owns its own rate
   limiting, namespace pin, and event-index enforcement; `/v1/records` stayed
   authenticated and clean.

3. **Receipt sidecar format.** Download receipt as separate JSON, or embed in PDF metadata only?
   - Recommend: **both**. PDF metadata for inline verification; separate `.receipt.json` download for offline archive.

4. **Password-protected PDFs.** Support in V1 or defer?
   - Deferred past V2 as well. Still open; still requires a password prompt UX and
     complicates the flatten flow.

5. **Signature types beyond WebAuthn + drawn.** Typed-cursive-font signatures? Initials vs full signature?
   - Recommend: typed + initials in V3. V1 keeps scope tight.

6. ~~**Verification for non-Etch-signed PDFs uploaded to `/verify`.**~~
   **Resolved:** explicit "not verified" message, per the UX section above.

7. **Email delivery.** Resend integration for send-to-sign notifications is
   specified but unbuilt; senders currently hand-deliver the link. This is the
   largest remaining gap in V2 and the most likely next unit of work.

8. **R2 migration.** Local disk is fine at current volume. The trigger to move is
   either multi-host deployment or documents outliving a single server's disk;
   the code is already shaped for it.

---

## References

- [`CLAUDE.md`](../CLAUDE.md) — Etch repo conventions
- [`PROJECT_INDEX.md`](../PROJECT_INDEX.md) — existing API surface and module map
- [`records_api.py`](../etch/records_api.py) — SoR API this feature builds on
- [`auth.py`](../etch/auth.py) — API key auth to reuse for V3 accounts
- [`site/index.html`](../site/index.html) — existing landing (brand reference)
- [`assent_api.py`](../etch/assent_api.py) — event chain router
- [`assent_docs_api.py`](../etch/assent_docs_api.py) — E2EE ciphertext store
- [`specs/2026-07-31-assent-resize-multi-signature-design.md`](superpowers/specs/2026-07-31-assent-resize-multi-signature-design.md) — resizable fields + review/finalize design
- [`specs/2026-07-31-assent-customizable-qr-stamp-design.md`](superpowers/specs/2026-07-31-assent-customizable-qr-stamp-design.md) — customizable stamp design

---

## Next actions

1. Resend integration so a sender can send rather than copy a link (Open Decision 7).
   This is the largest functional gap in V2 — send-to-sign works end to end, but the
   sender has to deliver the link themselves.
2. Soft launch. Everything V1 promised has shipped, `assent.to` is configured, and the
   product has been sitting finished since April.

These are independent of each other and of any further signing work.
