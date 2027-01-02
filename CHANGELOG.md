# Changelog

All notable changes to Etch are documented here.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

### Changed

- **Assent: the signing pages send a Content-Security-Policy.** `deploy/Caddyfile.assent` allows scripts, workers
  and requests from the page's own origin only, no plugins and no framing, on the Assent routes of etch.locker and on
  assent.to. It also blocks a `?api=` override that points at another origin. The browser test runs behind the same header and
  fails on anything it blocks.

- **Assent: tests for the signing pages.** Vitest covers Sign, Send, Verify, the PDF flattening and host routing;
  `npm run test:e2e` runs self-sign and send-to-sign in Chromium against a throwaway local server.

- **Pages and docs say what a proof shows.** Checking a proof shows that Etch's records agree. Etch publishes no root
  elsewhere yet, so a proof can't rule out Etch rewriting its own chain. Wording that promised more is gone. The
  structure is called a hash chain, not a Merkle tree (the `mmr_root` field keeps its name). The Assent pages and spec make no e-signature statute or signature-level
  claim until counsel has reviewed them. The Assent home, footer, link preview and the C2PA docstring no longer promise
  more than that. `tests/test_claims.py` keeps these words out. The Assent bundle is rebuilt
  and includes the Send page's 30-day expiry text.
- **Assent keeps only a salted hash of a signer's email on the chain.** The server swaps `signer.email` for
  `email_hash`, HMAC-SHA256 with `ETCH_ASSENT_EMAIL_SALT`. Set it before this version starts (unset, signing with
  an email is refused), keep a safe copy of it out of the repo, and never change it. `docker-compose.yml` passes it on. Passkeys now sign an `etch-assent-passkey/2` statement naming the hash; one naming the
  plain email is refused. The typed name stays. Events from before keep their email and still verify.
  New `POST /v1/assent/email-hash`; `fetch_signed` uses it to recognise an approver.
- **The approval replay verifiers hold a `/2` passkey statement to the Assent event's `email_hash`.**
  `examples/plc_approval/verify.py` and `site/approval/verify.js` took whatever hash the statement named. The gateway
  now keeps the event's hash in its signed `approved` record (`signer.email_hash`), and both verifiers require the
  statement to name it, as `etch/passkey.py` does.
  It allows 30 per IP per hour, and a stamp carrying an email counts against the same 30, since its receipt
  returns the hash too.

### Added

- **Nightly database backup.** `deploy/etch-backup.{sh,service,timer}` dumps Postgres, restores the dump into a
  scratch database and checks the append-only chain tables kept their rows, encrypts it to a public key whose private
  half is kept off the server, copies it offsite with rclone and checks the copy's size; offsite copies are deleted after 30 days. Only then does it touch a
  last-good file for an outside watcher; a failed night also alarms with the reason.

- **A namespace key has its own hourly limit.** New documents and uploads sent with one count against the namespace
  (300 of each an hour), not the IP, so one server can send for many people. Without a key nothing changes.
- **Privacy notice on the signing site** (`/privacy`, `/assent/privacy`, linked from the footer and the identity
  panel): what the chain keeps forever, that older signatures keep the plain email, and 30 days for documents
  (encrypted backups for a limited time after that). No text names a go-live date; the Verify page reads it from the
  event.
- **Namespace plans and Assent approval counts.** A namespace key may be sent with a document's first Assent stamp;
  its finalize then counts as one approval in that namespace's month. Each namespace has a plan with a monthly
  allowance (`etch/plans.py`: Free 10 a month, Pro 500 a month at 19 USD). `GET /v1/account` shows it. Anonymous Assent and all
  verification work as before. The operator sets plans with `etch-billing`.
- **Square checkout, switched off.** `etch/billing.py` sells the paid plan through Square's hosted checkout once the
  `SQUARE_*` settings and `ETCH_SALES_OPEN=1` are set; until then nothing changes. See `docs/BILLING.md`.
  Before sales open it also: checks each payment's amount and currency against the price asked; raises an alarm with
  the answer-by date on an open chargeback, and ends the plan and cancels the subscription only once it is lost or
  accepted, never a newer purchase's (found by the sweep when the webhook is lost); keeps looking for a paid
  checkout's lost subscription, taking the one created closest to its payment and never another checkout's, raises a `Billing ALARM:` log line and still lets the customer cancel; judges a
  refund on the newest paid period; refuses the sandbox on every form of the public addresses; and places a
  payment made on an old checkout page after a newer checkout replaced it.
  It also cancels the subscription started by a payment it doesn't count (wrong amount, or an old page paid while
  the plan is on), keeps the plan on while a paid checkout's subscription is unfound, keeps looking for that
  subscription after a new purchase, and `etch-billing attach-subscription` attaches one found by hand.
  A chargeback on a renewal of an earlier purchase's subscription, after the customer bought again, raises an alarm
  and leaves the plan now alone; before, it raised nothing.
- **Billing alarms reach Alex.** Each alarm is saved in `etch_billing_alarms`; `deploy/etch-billing-alarms.timer`
  runs the new `etch-billing alarms` in the container, sends each one not yet sent through rising-services'
  `.alert.sh` and marks it sent, so none is lost when the container is recreated and none repeats. A check that
  can't run alarms too. The alarms no longer name the Square customer id, only the namespace and Square payment or
  dispute ids.
- **Portable approval receipt.** `etch-assent-receipt export <document_id>` writes one file with the signed PDF,
  the document's events and proofs, and the registered approver's public key; `verify <file>` checks it with no
  network. A changed PDF, another passkey or an edited event fails. For signatures that hold only the email's
  salted hash, `verify` says the email comes from the file and is not checked offline. It shows that the file and Etch's records
  agree; `--key` checks the approver's key against a fingerprint you hold, and `--root` checks one event's entry
  against a root you saved right after it.
- **Assent documents expire 30 days after upload.** `python -m etch.assent_expire` deletes older ciphertext and its
  write token; `deploy/etch-assent-expire.timer` runs it daily. The chain and receipts stay. The Send page says so.

- **Code approval replay page** (`site/approval/code`, https://etch.locker/approval/code/). Steps through a recorded run of
  the code demo, and says who approved any version of the program a visitor types in.
- **PLC code approval demo** (`examples/code_approval`). An agent changes a PLC program in git, a person signs for the
  exact lines, and only then does `main` move. `verify.py --program <file>` says who approved that exact file, or that
  nobody did. Both approval demos now share `examples/approval`.
- **`text_to_pdf(diff=...)`** puts a code diff in a sign-off document with its spacing intact.
- **Sample debrief page** (`site/debrief`, https://etch.locker/debrief/). A fictional night-shift debrief with a real
  receipt on the public chain. Visitors edit any line, or forge the receipt, and their browser shows it was caught.
  Never edit `debrief.json`: its stamp is permanent, and `tests/test_debrief.py` fails if the files drift from it.

### Fixed

- **A database restart no longer fails the next request.** Pooled connections are checked before use (`pool_pre_ping`).
- **Assent: signing right after placing a field no longer fails.** Placing a field writes to the chain in the
  background; a signature tapped before that write came back used the same event index and was refused (409).
  Chain writes on the Sign page now go one at a time.
- **Assent: a sent link that can't be opened says why.** It used to show "Loading document…" forever.

- **A save that commits but then errors no longer forks the chain.** Records, DOOH and Assent now drop the
  namespace's cached chain when a save fails, so the next write rebuilds it from the database instead of reusing the
  leaf index of a row that was in fact stored.
- **Assent events no longer store anything derived from the client IP.** Events stored before this hold an `ip_hash`;
  the server removes it at startup. Chain hashes do not change. `ETCH_ASSENT_IP_SALT` is no longer used.
- **Assent rate limiters forget idle client IPs.** The in-memory limiters for stamps and uploads kept every client IP
  they had seen until restart. A key is now dropped once its window is empty, swept once per window, so an IP that
  never comes back is gone within two windows. The limits are unchanged.
- **Assent document uploads stop reading at 15 MB.** `POST` and `PUT /v1/assent/document` answer 413 as soon as the
  body passes the cap, or straight away when `Content-Length` says it will. `deploy/Caddyfile.assent` caps request
  bodies too: 15 MiB for documents, 65 MiB for the rest of `/v1`.
- **`/health` now checks the database and the document folder**, and answers 503 when either fails. It used to answer
  "ok" without looking. assent.to/health now reaches the API instead of the app page.
- **Assent: a finalized document now accepts no further events.** `POST /v1/assent/stamp` answers 409 for any event
  on a document that already has a `finalized` event.
- **Assent stamps are committed one at a time.** Each event index of a document is accepted once; another stamp for
  the same index gets 409. A stamp whose row cannot be saved now leaves no leaf in the chain.
- **Records and DOOH receipts: a failed save returns 503 and leaves no leaf.** `POST /v1/records` used to return a
  receipt for a record it never stored; `POST /v1/dooh/receipts` kept the leaf after its 503. Both now append and save
  under the namespace's write lock, shared with Assent, and take the leaf back if the save fails.
- **Assent: a signing link opened after signing shows the signed copy.** It used to offer the finished document for
  signing again, add a `created` event and warn of tampering.
- **Signature boxes were invisible on every page but the active one.** On a phone, page 2 showed no box until it was
  tapped, and that tap added a second one. Every page now shows its fields, and a request to a registered approver
  never gets a second box.
- **The evidence checkers accepted a log that starts over partway through**, which someone holding the gateway's keys
  could have used to hide a change. `verify.py` and the replay page now reject it.

## [0.4.0] — 2026-12-22

### Changed

- **New homepage.** It leads with human approval of agent actions and a chain the visitor can break: every seal is
  computed in the browser with the formula in `chain.py`. The endpoint table is gone in favour of `/docs`, as are
  the C2PA comparison, the "sub-millisecond" claim and the claim that content is never transmitted, which was
  false when posting `content` instead of a hash. `tests/test_homepage.py` checks the example against `AuditChain`.
- **The approval replay page** now shares the homepage's look. Its words, recording and checker are unchanged.

### Added

- **Registered approvers.** A company registers each approver's passkey once, with `etch-approvers invite`
  and `confirm`. `request_signature(approver=...)` then sends to that person, and `fetch_signed` raises
  `NotApproved` unless their passkey signed the document that was sent. The approver list is a local file
  that Etch never sees. The invite is encrypted, and a 12-character code read out by the approver catches a
  leaked link. The MCP server can list approvers but not add them. The PLC demo uses it, and its offline
  checker verifies the approver's signature.
- **Approval replay page** (`site/approval`, https://etch.locker/approval/). Steps through a recorded run of the
  PLC demo and checks its evidence in the visitor's browser. `tests/test_approval_replay.py` keeps that
  checker in agreement with `verify.py`.
- **PLC approval demo** (`examples/plc_approval`). An agent proposes a setpoint change, a person signs
  it in Assent, and only then does a gateway write it to a simulated PLC over Modbus TCP. Every step is
  signed and committed to Etch, including refusals and changes made behind the gateway's back. The
  exported evidence is checked offline by a standalone script.
- **Assent paper intake** (`/scan`). Photograph the pages of a pen-filled paper form and get one
  clean PDF to email back. The browser finds and straightens each page, flattens the lighting,
  removes yellow highlighter while keeping every ink colour, and flags highlighted spots that
  look empty. The PDF goes out through the phone's share sheet or a download; photos and PDF
  never leave the device. The PDF is anchored with a new `scanned` opener event and the existing
  verify stamp. Design: `docs/superpowers/specs/2026-12-03-assent-paper-intake-design.md`.
- **`scan_commitment`** on Assent events: the SHA-256 of the scan manifest attached inside the PDF.
  It is bound into the chain payload, so the scan details are verifiable by whoever holds the PDF
  and invisible to everyone else. The Verify page checks it when a scanned PDF is dropped in.

### Fixed

- **The homepage install command** named `etch`, which is someone else's package. It is `etch-provenance`.
- **Tapping the signature box asks a registered approver for their passkey.** It opened the drawing pad, and
  the drawn signature was then refused.
- **Assent documents fit phone screens.** Pages were always drawn at desktop width and ran off the side.
- **Passkey signatures can be checked.** Assent kept the signature but dropped the public key and signed
  data, so nobody could verify one. It also covered only the PDF hash, not the name. The passkey now
  signs a statement naming the document, its hash and the signer, and everything needed to check it is
  stored in `signer.passkey`. The server refuses one that doesn't verify; `fetch_signed` and the Verify
  page check it independently. Older passkey signatures are reported as uncheckable.
- **Assent proofs now cover who signed.** The chain committed to the PDF's hash but not to the signer,
  event type or position, so whoever ran the database could change a name and every proof still passed.
  Each event's payload now carries `event_sha256`, and proofs return its preimage as `event_json`
  (without the signer's user agent, which stays unpublished). `chain_intact` turns false if a stored
  event was edited, `fetch_signed` refuses a signer that doesn't match and reports `signer_on_chain`,
  and the Verify page checks it in the browser. Older records are unchanged and are reported as not
  covered.
- **Assent finds signature lines on two more kinds of flat form.** A lone `X` before or over a
  line is now read as a sign-here mark: the caption under the line names the field ("Parent/Caretaker
  Signature" → signature, "Date" → date), where before the `X` itself became the label and the line
  a plain text blank. Pages whose text is drawn in Type3 fonts with no Unicode map (PA DHS's CD 338
  reads as glyph codes) are now recognised as unreadable: their signature block is found by shape (the
  widest free-standing captioned rule is the signature, a shorter one beside it the date), and their
  broken font sizes no longer make every rule look written on. Regression tests run both blank forms
  through detection in Node.
- **The legacy chain survives a restart.** The global chain behind `/v1/proof` and `/v1/c2pa` lived
  only in memory, so after every restart the next write got leaf 0 again. It collided with the stored
  leaf, failed to persist, and still returned a receipt. The server now restores it from `etch_proofs`
  at startup and refuses to start if it can't. Namespaced chains now also fail a request instead of
  falling back to genesis when the database can't be read. `GET /v1/c2pa/manifest/{id}` rebuilds the
  inclusion proof from stored rows instead of returning an empty one after a restart.

## [0.3.0] — 2026-11-08

### Added

- **Assent MCP server** (`etch-assent-mcp`, `pip install "etch-provenance[mcp]"`). An agent asks a human
  to sign and gets a link back. `request_signature` renders plain text to a sign-off PDF, or
  takes an existing PDF. It encrypts locally in the browser's format (`[IV || CT]`,
  `#key=…&wt=…`), uploads ciphertext, and stamps `uploaded` at index 0. Etch never holds the
  key. The core is `etch/assent_agent.py`, with no MCP dependency.
  `signature_status` reports progress (sent → opened → signing → finalized) and whether the
  opened copy matches what was sent. `fetch_signed` decrypts the signed return, accepts it only
  when its hash equals the `finalized` event, and recomputes the inclusion proof locally.
- **Etch Assent** (`/v1/assent/*`) — client-side PDF signing with an anonymous
  provenance chain. The PDF never reaches the server; only hashes and event
  metadata do. Events are pinned to the `assent/public` namespace and capped at
  32 per document; per IP, 30 new documents and 600 follow-on events an hour.
  - `POST /v1/assent/stamp` — commit an `assent.event`
  - `GET /v1/assent/chain/{document_id}` — event chain with integrity check
  - `GET /v1/assent/records/{record_id}` and `…/proof` — public receipt + inclusion proof
  - `GET /v1/assent/verify?hash=` — find events by document hash
- **Assent send-to-sign (E2EE)** — opaque ciphertext store at
  `/v1/assent/document`. The browser encrypts with AES-256-GCM and keeps the key
  in the URL fragment, which browsers never transmit, so Etch cannot decrypt what
  it holds. 10 uploads per IP per hour, 15 MB cap, disk path via
  `ETCH_ASSENT_DOC_DIR`.
- **Capability token for document replacement** — `PUT /v1/assent/document/{id}`
  now requires the `X-Assent-Write-Token` issued at upload time, so possession of
  a document ID is no longer sufficient to overwrite it. The sender bakes the
  token into the share link's fragment, so the server never sees it in transit.
- **Multi-field signing with a review/finalize gate** — several signature fields
  per document, each independently placed, resized, and dragged; a review stage
  between placing and finalizing.
- **Customizable verification stamp** — the QR verification stamp is draggable,
  resizable, and can be switched off entirely.
- **DOOH playback receipts** (`/v1/dooh/*`) — bilaterally-signed proof that a
  creative ran on a specific screen at a specific time, anchored in an
  advertiser-owned namespace. Ships with an offline verifier, an ed25519 keypair
  and identity-manifest model, an `EtchSubmitter` client, and a reference player.
  Spec: [`docs/dooh-spec.md`](docs/dooh-spec.md) (CC-BY 4.0).
- **Glyph** — 8-character Crockford-base32 shortcodes encoding a 32-bit
  `proof_id` plus an 8-bit checksum over the content hash, so typos and
  fabrications are caught before a database lookup. Adds a bar sigil renderer and
  a server-rendered public resolver at `/g/{shortcode}` (plus `.json` and `.png`).
- **etchmark** — inaudible spread-spectrum audio watermark carrying an Etch
  shortcode, with sync recovery and CRC-12 payload framing.
  `POST /v1/proof/{proof_id}/embed-audio` returns lossless 16-bit PCM WAV;
  `POST /v1/proof/extract-audio` recovers the shortcode and resolves it. WAV and
  FLAC are read natively; MP3/AAC/Opus go through `ffmpeg` when it is on `PATH`.
  The watermark is a *pointer* to a chain record, never a proof in itself.
- **`if_changed` on `POST /v1/records`** — with `record.id` set, Etch looks up the
  latest record for that `(namespace, external_id, record_type)` and, if the
  `record_hash` is unchanged, returns the existing receipt with
  `"deduplicated": true` without appending. Opt-in on purpose: the chain is
  append-only, and re-registering unchanged content is a legitimate timestamped
  re-attestation, so the default must never silently deduplicate.
- **`GET /v1/records/stats`** — per-namespace append vs. dedup counters, so the
  saving from `if_changed` is measurable rather than asserted.
- **Structured logging setup** — uvicorn only configures its own loggers, so
  `etch.*` log lines were being dropped, including the dedup line that is the only
  trace a suppressed write leaves. Level via `ETCH_LOG_LEVEL` (default `INFO`).

- **Assent field detection.** Fields are found when a PDF opens, entirely in the
  browser. Fillable PDFs import their own form fields (text, checkbox, radio,
  signature) at the exact widget boxes with existing values; the finalized PDF
  draws the values and strips the original widgets so no viewer paints an empty
  field over them. Flat PDFs get suggested fields from underscore runs, drawn
  underlines, captions under a line, empty table cells (labelled by the cell to
  their left), checkboxes in every form Word produces — Wingdings / Wingdings 2
  symbols, ☐ glyphs, content controls, legacy form checkboxes, drawn squares —
  plus `( )` and `[ ]` blanks, and bare labels like `Name:`. A box the document
  prints as ☑ comes in checked; unchecking it paints the printed mark out.
  Designed forms (InDesign / government templates — light field boxes on a
  tinted panel, question printed at the top of each box) get a field under
  each question; centered column headers, yes/no-only questions, paragraph
  boxes and "office use only" panels are left alone. A blank repeated at the
  same spot on every page (a running "Applicant name" header) is one value.
  An auto-filled date beside a signature line is kept only if that line was
  signed. Date blanks prefill today; name and email blanks follow
  the identity panel. Detected signature boxes are suggestions: they don't block
  finishing and only reach the chain when signed.
- Assent checkbox fields, placeable by hand as well as detected.

### Changed

- **Published on PyPI as `etch-provenance`.** `etch` on PyPI is an unrelated project, so
  `pip install etch` never installed this one, and v0.2.0 never reached PyPI. The import
  is still `import etch`.
- A document can now be finalized on text fields alone; a signature field is no
  longer required.
- The verification stamp shrank from a full-width banner to a corner badge.
- A signed Assent signature field can still be moved and resized while placing;
  the finalized PDF contain-fits the ink into the box instead of stretching it.
- Assent text fields fit their text by default: one line tall, 120pt wide while
  empty, then hugging the typed text as it grows and shrinks (trailing spaces
  trimmed on blur), so a field stops covering the page around it. A manual resize
  pins the box; a **fit** button snaps it back. Fields resize down to one glyph
  by one line, and the finalized text is vertically centered in its box.
- `POST /v1/proof/batch` accepts up to 1000 items per request.

### Fixed

- **DOOH proofs bind the bundle.** The verifier compared `bundle_hash` to `etch_proof.record_hash`,
  a field the chain leaf doesn't commit to, so a genuine proof for one receipt could be re-pointed at
  another bundle and pass, even against a trusted root. `EtchProof` now carries `payload_json`, and
  `verify_bundle` requires it to hash to `payload_hash` and name the bundle. **Breaking for verifiers:**
  a proof without `payload_json` fails; `GET /v1/dooh/receipts` returns it for anchored bundles.
- **Send-to-sign verify links resolve.** The link and QR stamped on every send-to-sign PDF carry
  the server-issued document id, which has no `doc_` prefix; the Verify page rejected it as an
  "Unrecognized identifier". Any token that isn't a record id is now looked up as a document id.
- **Proofs now bind the content hash.** Every chain payload included a `registered_at` that was
  never stored, so a verifier could recompute `leaf_hash` and `mmr_root` but couldn't connect
  `payload_hash` to the content: that link rested on Etch's database. The exact hashed payload
  is now stored (`payload_json` on `etch_records` and `etch_proofs`, added at startup) and
  returned by the `/v1/records`, `/v1/assent` and `/v1/c2pa` proofs. The verification steps go
  from 2 to 4, and the SDK's `InclusionProof` gains `payload_json` and `verify()`. Older rows were
  recovered with `python -m etch.backfill_payloads`, which brute-forces `registered_at` over the
  doubles just below the stored chain timestamp. Production: 137,663/137,663 recovered
  (2026-11-03), each one an exact SHA-256 preimage.

- Assent's rate limit counted every event, so one long form with several
  signature lines used most of an office NAT's hourly budget. The per-IP limit
  is now on new documents (30/hour), with a 600/hour flood guard on follow-on
  events. A refused `created` event no longer leaves the session dead: the
  client retries it before the next write, and a 429 explains itself instead
  of surfacing the raw API detail.
- The drawn-signature pad opens as a modal instead of at the bottom of the
  sidebar, where it was off-screen when signing deep in a long document.
- Drawn signatures are stamped with a transparent background, so the ink no
  longer erases the signature line it's placed on.
- Index `idx_records_ns_ext` on `(namespace_id, external_id, record_type)` keeps
  the `if_changed` lookup flat as external IDs accumulate, instead of degrading
  into a scan.
- Assent field placement is predictable, and a placed signature no longer hides
  text beneath it.
- Assent "remove field" and "remove stamp" work — pressing them no longer starts
  a drag on the field, which had swallowed the click and opened the signature pad.

### Removed

- Internal outreach documents and infrastructure details are no longer committed
  to the public repository (`docs/_private/` is now gitignored).

## [0.2.0] — 2026-03-27

### Added

- **System of Record API** (`/v1/records/*`) — namespace-isolated chains with API
  key authentication. Keys are formatted `etch_{live|test}_sk_{token}` and stored
  only as SHA-256 hashes. Includes cursor pagination, self-contained inclusion
  proofs, and `GET /v1/chain/root`.
- **C2PA compatibility layer** (`/v1/c2pa/*`) — register, retrieve, verify, and
  bridge C2PA manifests against the Etch chain, for EU AI Act provenance work.
- **Batch registration** — `POST /v1/proof/batch`.
- **Landing site** (`site/index.html`) and deployment infrastructure: Dockerfile,
  `docker-compose.yml`, and reverse-proxy configuration.

## [0.1.0] — 2026-03-18

### Added

- Initial extraction of Etch as a standalone project: the audit hash chain
  (`AuditChain`, `ChainEntry`, `InclusionProof`), offline verification via
  `verify_inclusion_proof()`, and the legacy `/v1/proof/*` registration API.
- Async Python SDK (`EtchClient`).
- CI matrix across Python 3.11/3.12/3.13 with ruff linting, and a release
  workflow publishing to PyPI via OIDC trusted publishing.

[Unreleased]: https://github.com/maco144/Etch/compare/v0.4.0...HEAD
[0.4.0]: https://github.com/maco144/Etch/compare/v0.3.0...v0.4.0
[0.3.0]: https://github.com/maco144/Etch/releases/tag/v0.3.0
[0.2.0]: https://github.com/maco144/Etch/releases/tag/v0.2.0
