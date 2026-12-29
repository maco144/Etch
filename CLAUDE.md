# CLAUDE.md — Etch

## What is Etch?

Content provenance on a tamper-evident hash chain. Register, verify, and prove content existed at a point in time. Privacy-preserving (content never stored, only SHA-256 hashes).

## Quick Reference

```bash
# Setup
python -m venv .venv && source .venv/bin/activate
pip install -e ".[dev]"

# Run tests
pytest

# Run server (default port 8100)
uvicorn etch.server:app --reload

# Lint
ruff check etch/ tests/
```

## Architecture

- **chain.py** — Core: linear hash chain (`AuditChain`; the `mmr_root` name is historical), inclusion proofs, offline checks
- **chain_manager.py** — Namespace-isolated chain manager (per-tenant chains for SoR API)
- **api.py** — FastAPI router at `/v1/proof/*` (legacy: register, verify, lookup, batch, stats)
- **records_api.py** — FastAPI router at `/v1/records/*` (SoR API, namespace-isolated, API key auth)
- **c2pa.py** — FastAPI router at `/v1/c2pa/*` (C2PA manifest bridge, for EU AI Act provenance work; no compliance claim)
- **assent_api.py** — FastAPI router at `/v1/assent/*` (anonymous PDF-signer event chain)
- **assent_docs_api.py** — FastAPI router at `/v1/assent/document/*` (E2EE ciphertext store; `assent_expire.py` deletes it 30 days after upload)
- **assent_agent.py / assent_mcp.py** — Assent sender for agents (text→PDF, local E2EE, sign link) + stdio MCP server `etch-assent-mcp`
- **approvers.py / enroll.py** — Local registry of trusted approver passkeys; `etch-approvers` CLI (invite → code → confirm). Never expose adding approvers over MCP
- **receipt.py** — `etch-assent-receipt export|verify`: one file (signed PDF, events, proofs, approver key) checked offline
- **passkey.py** — Verifies Assent passkey signatures (TypeScript twin: `assent-app/src/lib/passkey.ts`)
- **dooh_api.py** — FastAPI router at `/v1/dooh/*` (playback receipts); SDK in **dooh/**
- **glyph.py / glyph_api.py** — Shortcodes + bar sigils; public resolver at `/g/{shortcode}`
- **watermark/ + watermark_api.py** — `etchmark` audio watermark; embed/extract endpoints
- **plans.py** — Plans (prices + allowances, one place), Assent approvals per namespace per month; `etch-billing` operator CLI
- **billing.py / billing_api.py** — Square hosted checkout, off without `SQUARE_*`; `/v1/account*`, `/v1/billing/square`. Spec: docs/BILLING.md
- **auth.py** — API key authentication (`etch_{mode}_sk_{token}`), namespace bootstrap
- **models.py** — SQLAlchemy ORM: `ProofRecord`, `Namespace`, `ApiKey`, `RecordEntry`, plus Assent usage and billing tables
- **db.py** — Async DB sessions (SQLite default, PostgreSQL via `ETCH_DATABASE_URL`)
- **sdk.py** — Async Python SDK (`EtchClient`) with legacy + v2 API support
- **backfill_payloads.py** — One-off recovery of `payload_json` for rows written before it was stored
- **server.py** — FastAPI app with lifespan (auto-creates tables, bootstraps namespaces, configures `etch` loggers)

## Key Patterns

- Global singleton chain via `get_chain()` / `log_event()` in chain.py
- Thread-safe chain operations (threading.Lock)
- Persist hook pattern: chain calls sync hook after append (outside lock)
- **Every chain write must persist `entry.payload_json`** (the `payload_json` column). It is the only link from `payload_hash` to the content hash; a router that drops it ships proofs that can't be tied to content. Proof endpoints return it alongside `chain.RECORD_COMMIT_VERIFICATION_STEPS`
- New columns on existing tables go in `db._ADDED_COLUMNS` (nullable); `create_all` never alters a deployed table
- API tests use httpx ASGITransport with mocked DB layer
- `asyncio_mode = "auto"` in pytest config
- The chain is append-only and every root hashes the previous one — nothing is ever deleted or compacted, so write-amplification is permanent. A write-only API invites clients to re-register their whole working set every run; `POST /v1/records` takes `if_changed: true` (with `record.id`) to make that cheap: one indexed lookup on `idx_records_ns_ext`, and an unchanged `record_hash` returns the existing receipt with `deduplicated: true` instead of appending. It is opt-in on purpose — re-registering unchanged content is a legitimate timestamped re-attestation, so the default must never silently deduplicate.

## Environment Variables

- `ETCH_DATABASE_URL` or `DATABASE_URL` — DB connection string (default: `sqlite+aiosqlite:///./etch.db`)
- `ETCH_LOG_LEVEL` — Level for the `etch` loggers (default: `INFO`)
- `ETCH_ASSENT_DOC_DIR` — Assent ciphertext storage (default: `/var/etch/assent-documents`)
- `ETCH_ASSENT_BASE_URL` / `ETCH_ASSENT_API_URL` / `ETCH_ASSENT_HOME` — MCP side only: link host, API host, local key + signed-PDF store

## Documentation Map

- **README.md** — public front door: full endpoint tables, auth, configuration
- **CHANGELOG.md** — Keep a Changelog; `v0.4.0` is the latest release, everything since is Unreleased
- **PROJECT_INDEX.md** — repo map, module-by-module; read before exploring
- **docs/ETCH_ASSENT_SPEC.md** — Assent; sections marked *as built* are authoritative,
  *planned* ones may not exist yet
- **docs/dooh-spec.md** — DOOH protocol; the trust model section is non-negotiable context
- **etch/dooh/README.md** — DOOH SDK quickstart
- **assent-app/README.md** — Assent frontend build + architecture
- **docs/BILLING.md** — Square settings, sandbox test, opening and closing sales
- **docs/RELEASING.md** — release procedure (PyPI via OIDC). The PyPI name is `etch-provenance`; `etch` there is an unrelated project. Bump `pyproject.toml` and `etch/__init__.py` together

## Conventions

- Python 3.11+, ruff line-length 120. Ruff is pinned exactly in the `dev` extra: new default rules land in minor releases and would turn CI red with no code change, so bump it deliberately and fix what it finds
- License: Rising Sun License v1.0
