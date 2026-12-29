"""
Etch Assent — public, anonymous-write endpoints for the client-side PDF signer.

This router exposes a narrowly-scoped surface that lets the Assent web app
commit signing events to Etch without an API key. All writes are pinned to
the well-known namespace ``assent/public`` and rate-limited per client IP.

The authenticated SoR API (:mod:`etch.records_api`) remains the canonical way
to read the chain — ``GET /v1/records`` and ``/v1/records/{id}/proof`` both
require a Bearer token. To keep the Assent flow fully anonymous, this router
mirrors the key read surfaces for ``assent/public`` only:

    POST /v1/assent/stamp                      — append an assent.event record
    GET  /v1/assent/chain/{document_id}         — event chain for a document
    GET  /v1/assent/records/{record_id}         — single receipt
    GET  /v1/assent/records/{record_id}/proof   — inclusion proof
    GET  /v1/assent/verify?hash={sha256_hex}    — find events by document hash
    POST /v1/assent/email-hash                  — the salted hash stored in place of a signer email

Rate limits per IP per hour (in-memory sliding window): 30 new documents, 600 follow-on events, and 30 email
hashes, counting both /email-hash and every stamp that carries a signer email.

Deployment note: run with ``uvicorn --workers 1``. The limiter is per-process,
so multiple workers multiply the effective cap.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import logging
import os
import time
from collections import deque
from threading import Lock
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from . import plans
from .auth import AuthContext, optional_auth
from .chain import RECORD_COMMIT_VERIFICATION_STEPS, canonical_payload, verify_payload_binding
from .chain_manager import get_chain_manager
from .db import get_session
from .models import Namespace, RecordEntry, generate_record_id
from .passkey import STATEMENT_TYPE, PasskeyError, statement_type, verify_passkey

logger = logging.getLogger(__name__)

assent_router = APIRouter(tags=["Etch Assent"])


# ---------------------------------------------------------------------------
# Configuration
# ---------------------------------------------------------------------------

ASSENT_NAMESPACE_ID = "assent_public"
ASSENT_NAMESPACE_NAME = "assent/public"

RATE_LIMIT_WINDOW_SECONDS = 3600
# The per-IP limit is on *new documents* (event_index 0), because that is the
# only thing an IP can multiply: every document is already capped at
# MAX_EVENTS_PER_DOCUMENT and its events must arrive in strict index order.
# Counting every event instead made one 12-page form with five signature
# lines (~12 events) eat most of an hour's budget for a whole office NAT.
NEW_DOCUMENTS_PER_WINDOW = 30
# Follow-on events (fields, signatures, finalize, a recipient's events on a
# sender's chain) get a loose flood guard on top of the per-document cap.
FOLLOW_ON_EVENTS_PER_WINDOW = 600

# Bumped from 16KB → 32KB so WebAuthn attestation blobs (typically 4–8KB, up to
# ~20KB for some authenticators) fit without truncation.
MAX_PAYLOAD_BYTES = 32 * 1024
MAX_EVENTS_PER_DOCUMENT = 32

# "uploaded" is emitted by the sender in the send-to-sign (V2) flow the moment
# they push ciphertext to /v1/assent/document. It carries the plaintext SHA-256
# the sender saw locally, so the chain later binds the ciphertext-the-server-
# held to the plaintext-the-recipient-signed. Without it, an adversarial sender
# could claim after the fact that a different PDF was the one they sent.
# "scanned" opens a paper-intake document: the browser cleaned phone photos of a
# pen-filled form into a PDF. It carries scan_commitment, the SHA-256 of the scan
# manifest attached inside that PDF, so the chain binds the scan details without
# revealing them. Like "uploaded", it is only valid as the first event.
VALID_EVENT_TYPES = {"uploaded", "created", "scanned", "field_added", "signed", "countersigned", "finalized"}

# The chain never deletes a row, so a signer's email is stored only as HMAC-SHA256(salt, email). The salt lives in
# the server's environment, never in the repo, so nobody can test guesses against the public chain offline.
# Events stamped before this keep the plain email they were stamped with.
EMAIL_SALT_ENV = "ETCH_ASSENT_EMAIL_SALT"


class EmailHashUnavailable(RuntimeError):
    """No salt is configured, so an email cannot be stored at all."""


def email_hash(email: str) -> str:
    """The salted hash stored on the chain in place of ``email``. Case and surrounding spaces don't count."""
    salt = os.environ.get(EMAIL_SALT_ENV)
    if not salt:
        raise EmailHashUnavailable(f"{EMAIL_SALT_ENV} is not set")
    return hmac.new(salt.encode(), email.strip().lower().encode(), hashlib.sha256).hexdigest()

# ---------------------------------------------------------------------------
# IP rate limiter (in-memory, sliding window)
# ---------------------------------------------------------------------------

class _SlidingWindowLimiter:
    """Per-key sliding window counter. Not durable across restarts — fine for V1."""

    def __init__(self, window_seconds: int, max_requests: int) -> None:
        self._window = window_seconds
        self._max = max_requests
        self._buckets: dict[str, deque[float]] = {}
        self._lock = Lock()
        self._last_sweep = time.time()

    def check(self, key: str) -> bool:
        now = time.time()
        cutoff = now - self._window
        with self._lock:
            # Keys are raw client IPs. Once per window, drop every key whose window is
            # empty, so an IP that never comes back is gone within two windows.
            if now - self._last_sweep >= self._window:
                self._sweep(cutoff)
                self._last_sweep = now
            bucket = self._buckets.setdefault(key, deque())
            while bucket and bucket[0] < cutoff:
                bucket.popleft()
            if len(bucket) >= self._max:
                return False
            bucket.append(now)
            return True

    def _sweep(self, cutoff: float) -> None:
        """Delete every bucket with no request inside the window. Caller holds the lock."""
        stale = [key for key, bucket in self._buckets.items() if not bucket or bucket[-1] < cutoff]
        for key in stale:
            del self._buckets[key]

    def reset(self) -> None:
        with self._lock:
            self._buckets.clear()


_limiter = _SlidingWindowLimiter(RATE_LIMIT_WINDOW_SECONDS, NEW_DOCUMENTS_PER_WINDOW)
# A server that sends for many people is one IP. With a namespace key its new documents, and its uploads
# (assent_docs_api), count against the namespace instead; the monthly allowance still applies.
KEYED_DOCUMENTS_PER_WINDOW = 300
_keyed_limiter = _SlidingWindowLimiter(RATE_LIMIT_WINDOW_SECONDS, KEYED_DOCUMENTS_PER_WINDOW)
_followon_limiter = _SlidingWindowLimiter(RATE_LIMIT_WINDOW_SECONDS, FOLLOW_ON_EVENTS_PER_WINDOW)
EMAIL_HASHES_PER_WINDOW = NEW_DOCUMENTS_PER_WINDOW
_email_hash_limiter = _SlidingWindowLimiter(RATE_LIMIT_WINDOW_SECONDS, EMAIL_HASHES_PER_WINDOW)


def _client_ip(request: Request) -> str:
    # Respect an X-Forwarded-For header placed by our reverse proxy (Caddy).
    forwarded = request.headers.get("x-forwarded-for")
    if forwarded:
        return forwarded.split(",")[0].strip()
    if request.client is None:
        return "unknown"
    return request.client.host


# ---------------------------------------------------------------------------
# Namespace bootstrap
# ---------------------------------------------------------------------------

async def ensure_assent_namespace() -> None:
    """Idempotently create the public assent namespace at startup."""
    try:
        async with get_session() as session:
            result = await session.execute(
                select(Namespace).where(Namespace.namespace_id == ASSENT_NAMESPACE_ID)
            )
            existing = result.scalar_one_or_none()
            if existing is None:
                session.add(Namespace(namespace_id=ASSENT_NAMESPACE_ID, name=ASSENT_NAMESPACE_NAME))
                logger.info(f"[Etch] Bootstrapped namespace {ASSENT_NAMESPACE_ID}")
    except Exception as exc:
        logger.warning(f"[Etch] Assent namespace bootstrap failed: {exc}")


async def clear_stored_ip_hashes() -> int:
    """Remove the ``ip_hash`` that older events stored beside the event. Returns the number of rows changed.

    The chain is untouched: the leaf commits to ``metadata["event"]`` (via ``event_sha256``), never to
    ``ip_hash``, and the event is written back as it was. Idempotent; runs at startup."""
    try:
        async with get_session() as session:
            rows = (await session.execute(select(RecordEntry).where(
                RecordEntry.namespace_id == ASSENT_NAMESPACE_ID,
                RecordEntry.metadata_json.contains('"ip_hash"', autoescape=True),
            ))).scalars().all()
            changed = 0
            for row in rows:
                try:
                    meta = json.loads(row.metadata_json)
                except ValueError:
                    logger.warning(f"[Etch] Record {row.record_id} has unreadable metadata_json; left as is")
                    continue
                if isinstance(meta, dict) and "ip_hash" in meta:
                    del meta["ip_hash"]
                    row.metadata_json = json.dumps(meta)
                    changed += 1
    except Exception as exc:
        logger.warning(f"[Etch] Clearing stored ip_hash failed, will retry at next start: {exc!r}")
        return 0
    if changed:
        logger.info(f"[Etch] Cleared ip_hash from {changed} stored Assent events")
    return changed


# ---------------------------------------------------------------------------
# Pydantic models
# ---------------------------------------------------------------------------

class AssentEvent(BaseModel):
    kind: str = Field(default="assent.event", description="Record kind — must be 'assent.event'")
    schema_version: int = Field(default=1, ge=1)
    document_id: str = Field(min_length=4, max_length=128, description="Stable document identifier")
    event_type: str = Field(description="created | field_added | signed | countersigned | finalized")
    document_hash: str = Field(description="SHA-256 hex (64) of the PDF bytes after this event")
    parent_hash: str | None = Field(None, description="document_hash of the previous event")
    event_index: int = Field(ge=0)
    signer: dict[str, Any] | None = None
    location: dict[str, Any] | None = None
    timestamp: str | None = Field(None, description="Client-provided ISO 8601 timestamp")
    client_metadata: dict[str, Any] | None = None
    scan_commitment: str | None = Field(
        None, description="SHA-256 hex of the scan manifest embedded in the PDF (scanned events only)"
    )


class EmailHashRequest(BaseModel):
    # Not blank once trimmed: stamp stores no hash for a blank email, so a hash of one could never verify.
    email: str = Field(min_length=1, max_length=320, pattern=r"\S")


class EmailHashResponse(BaseModel):
    object: str = "assent.email_hash"
    email_hash: str = Field(description="HMAC-SHA256 hex of the lower-cased email, with a salt only Etch holds")


class AssentReceipt(BaseModel):
    id: str
    object: str = "assent.receipt"
    document_id: str
    event_type: str
    event_index: int
    document_hash: str
    parent_hash: str | None = None
    leaf_hash: str
    mmr_root: str
    chain_position: int
    namespace: str = ASSENT_NAMESPACE_NAME
    server_timestamp: float
    client_timestamp: str | None = None
    verification_url: str
    signer: dict[str, Any] | None = None
    location: dict[str, Any] | None = None
    scan_commitment: str | None = None


class AssentChainResponse(BaseModel):
    object: str = "assent.chain"
    document_id: str
    namespace: str = ASSENT_NAMESPACE_NAME
    events: list[AssentReceipt]
    event_count: int
    chain_intact: bool


class AssentVerifyResponse(BaseModel):
    object: str = "assent.verify"
    hash: str = Field(description="SHA-256 hex queried")
    match_count: int = Field(description="Number of events with this document_hash")
    document_ids: list[str] = Field(description="Unique document_ids across matches")
    events: list[AssentReceipt] = Field(description="Matching events, ordered by chain position")


class AssentInclusionProof(BaseModel):
    """Inclusion proof. Any party can recompute leaf_hash and mmr_root from
    the published fields offline, which shows Etch's records agree (Etch
    publishes no root elsewhere, so not that it never rewrote them). Mirrors ``/v1/records/{id}/proof`` but pinned to the public
    assent namespace and anonymous."""

    object: str = "inclusion_proof"
    record_id: str
    leaf_index: int
    leaf_hash: str
    mmr_root: str
    prev_root: str
    payload_hash: str
    payload_json: str | None = Field(
        None, description="Exact preimage of payload_hash; names record_hash. Null only for records not yet backfilled.")
    event_json: str | None = Field(
        None, description="Exact preimage of payload_json's event_sha256: signer, event type, position. Null for records "
                          "written before events were committed to the chain.")
    timestamp: float
    algorithm: str = "sha256"
    verification_steps: list[str]


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

ASSENT_VERIFICATION_STEPS = [
    *RECORD_COMMIT_VERIFICATION_STEPS,
    ("JSON.parse(payload_json).event_sha256 == SHA256(event_json)  -- event_json exactly as returned; it names the "
     "signer, event type and position. Records written before this was added have neither field"),
]


def _committed_event(event: dict[str, Any]) -> str:
    """The text ``event_sha256`` commits to: the whole event except ``client_metadata``.

    Proofs publish this text, and client_metadata holds the signer's user agent, which no endpoint returns."""
    return canonical_payload({k: v for k, v in event.items() if k != "client_metadata"})


def _stored_event(record: RecordEntry) -> dict[str, Any]:
    meta = json.loads(record.metadata_json) if record.metadata_json else {}
    return meta.get("event", {}) if isinstance(meta, dict) else {}


def _event_matches_chain(record: RecordEntry) -> bool:
    """False if the stored event is not the one the chain committed to. Older records commit to no event."""
    if record.payload_json is None:
        return True  # nothing stored to compare with; the proof says so by returning no payload_json
    payload = verify_payload_binding(record.payload_json, record.payload_hash)
    if payload is None:
        return False
    if "event_sha256" not in payload:
        return True
    return hashlib.sha256(_committed_event(_stored_event(record)).encode()).hexdigest() == payload["event_sha256"]


def _validate_hex(value: str, field: str) -> None:
    if len(value) != 64:
        raise HTTPException(status_code=422, detail=f"{field} must be 64-character SHA-256 hex")
    try:
        int(value, 16)
    except ValueError:
        raise HTTPException(status_code=422, detail=f"{field} must be hexadecimal")


def _event_to_receipt(record: RecordEntry) -> AssentReceipt:
    event = _stored_event(record)
    return AssentReceipt(
        id=record.record_id,
        document_id=event.get("document_id", record.external_id or ""),
        event_type=event.get("event_type", ""),
        event_index=int(event.get("event_index", 0)),
        document_hash=event.get("document_hash", record.record_hash),
        parent_hash=event.get("parent_hash"),
        leaf_hash=record.leaf_hash,
        mmr_root=record.mmr_root,
        chain_position=record.leaf_index,
        server_timestamp=record.created_at_exact or record.created_at.timestamp(),
        client_timestamp=event.get("timestamp"),
        verification_url=f"/verify/{record.record_id}",
        signer=event.get("signer"),
        location=event.get("location"),
        scan_commitment=event.get("scan_commitment"),
    )


# ---------------------------------------------------------------------------
# Routes
# ---------------------------------------------------------------------------

@assent_router.post("/v1/assent/stamp", summary="Commit an assent event (anonymous)")
async def stamp_event(
    event: AssentEvent, request: Request, auth: AuthContext | None = Depends(optional_auth),
) -> AssentReceipt:
    """
    Anonymously append an Etch Assent event to the ``assent/public`` namespace.

    No API key required. Rate limited per client IP. PDF contents never hit this
    endpoint — only hashes and event metadata.

    Optionally, a namespace key on the first event makes the document that namespace's:
    its finalize then counts as one approval in the namespace's month (etch.plans), and a
    namespace with none left this month gets 402 for a new document. The event itself is
    the same either way, and nothing about the namespace goes on the chain.
    """
    if event.kind != "assent.event":
        raise HTTPException(status_code=422, detail="kind must be 'assent.event'")
    if event.event_type not in VALID_EVENT_TYPES:
        raise HTTPException(
            status_code=422,
            detail=f"event_type must be one of {sorted(VALID_EVENT_TYPES)}",
        )

    _validate_hex(event.document_hash, "document_hash")
    if event.parent_hash is not None:
        _validate_hex(event.parent_hash, "parent_hash")
    if event.scan_commitment is not None:
        _validate_hex(event.scan_commitment, "scan_commitment")
    if event.event_type == "scanned" and event.event_index != 0:
        raise HTTPException(status_code=422, detail="scanned must be the first event")
    if event.event_index == 0 and event.parent_hash is not None:
        raise HTTPException(status_code=422, detail="first event must not have a parent_hash")
    if event.event_index > 0 and event.parent_hash is None:
        raise HTTPException(status_code=422, detail="non-first events require a parent_hash")

    # Cap JSON payload size to prevent obvious abuse
    raw = event.model_dump_json()
    if len(raw.encode()) > MAX_PAYLOAD_BYTES:
        raise HTTPException(status_code=413, detail="event payload too large")

    if event.signer:
        event = event.model_copy(update={"signer": _hash_signer_email(event.signer, request)})

    # A passkey signature that doesn't verify must never reach a chain that can't be corrected. Events with
    # method "webauthn" and no `passkey` still pass: tabs opened before this shipped send those. A statement
    # naming the plain email fails here too, since the stored signer now carries only its hash.
    if event.signer and "passkey" in event.signer:
        try:
            verify_passkey(event.model_dump())
        except PasskeyError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

    starts_document = event.event_index == 0
    owner = auth.namespace_id if auth and starts_document else None
    if owner:
        check_keyed_rate(_keyed_limiter, owner, "new documents")
    else:
        _check_rate(request, starts_document=starts_document)

    # One stamp at a time, from the count check to the saved row: otherwise two stamps for the same
    # event_index both pass the check, and a leaf whose save failed would stay in the chain.
    async with get_chain_manager().write_lock(ASSENT_NAMESPACE_ID):
        if owner:
            await _claim_for(owner, event.document_id)
        try:
            receipt = await _commit_event(event)
        except BaseException:
            if owner:
                await plans.unclaim_document(event.document_id)
            raise
        if event.event_type == "finalized":
            try:
                await plans.count_approval(event.document_id)
            except Exception as exc:  # the leaf is saved and can't be undone, so this is only logged
                logger.warning(f"[Etch] Assent approval count for {event.document_id} failed: {exc!r}")
        return receipt


def _hash_signer_email(signer: dict[str, Any], request: Request) -> dict[str, Any]:
    """The signer as stored: ``email`` swapped for ``email_hash``. Only Etch makes the hash, so a client
    cannot put a hash of its own on the chain. The receipt hands the hash back, so this counts as an email-hash
    lookup: it shares the per-IP count of ``/v1/assent/email-hash``, and the two can't be added up."""
    if "email_hash" in signer:
        raise HTTPException(status_code=422, detail="send signer.email; Etch stores only its salted hash")
    signer = dict(signer)
    email = signer.pop("email", None)
    if email is None:
        return signer
    if not isinstance(email, str) or len(email) > 320:
        raise HTTPException(status_code=422, detail="signer.email must be a string of at most 320 characters")
    if not email.strip():
        return signer
    # A /1 statement says nothing about this email, so its signature must not be stored next to the email's hash.
    # Tabs opened before /2 shipped send one: tell them to reload rather than call it a bad signature.
    if statement_type(signer.get("passkey")) not in (None, STATEMENT_TYPE):
        raise HTTPException(status_code=422, detail="this page is out of date: reload it and sign again")
    _check_email_hash_rate(request)
    signer["email_hash"] = _email_hash_or_503(email)
    return signer


def _email_hash_or_503(email: str) -> str:
    try:
        return email_hash(email)
    except EmailHashUnavailable as exc:
        logger.error(f"[Etch] Refusing to store a signer email: {exc}")
        raise HTTPException(status_code=503, detail="Etch cannot store signer emails right now") from exc


def _check_rate(request: Request, starts_document: bool) -> None:
    limiter = _limiter if starts_document else _followon_limiter
    if not limiter.check(_client_ip(request)):
        what = f"{NEW_DOCUMENTS_PER_WINDOW} new documents" if starts_document else f"{FOLLOW_ON_EVENTS_PER_WINDOW} events"
        raise HTTPException(
            status_code=429,
            detail=f"Rate limit: max {what} per IP per hour",
            headers={"Retry-After": str(RATE_LIMIT_WINDOW_SECONDS)},
        )


def check_keyed_rate(limiter: _SlidingWindowLimiter, namespace_id: str, what: str) -> None:
    if not limiter.check(namespace_id):
        raise HTTPException(
            status_code=429, detail=f"Rate limit: max {KEYED_DOCUMENTS_PER_WINDOW} {what} per namespace per hour",
            headers={"Retry-After": str(RATE_LIMIT_WINDOW_SECONDS)})


def _check_email_hash_rate(request: Request) -> None:
    if not _email_hash_limiter.check(_client_ip(request)):
        raise HTTPException(status_code=429, detail=f"Rate limit: max {EMAIL_HASHES_PER_WINDOW} email hashes per IP "
                            "per hour", headers={"Retry-After": str(RATE_LIMIT_WINDOW_SECONDS)})


async def _claim_for(owner: str, document_id: str) -> None:
    """Before any leaf: refuse a namespace with nothing left, and record that it owns the document."""
    try:
        if not await plans.has_allowance_left(owner):
            raise HTTPException(status_code=402, detail="This namespace has no Assent approvals left this month")
        await plans.claim_document(document_id, owner)
    except HTTPException:
        raise
    except IntegrityError as exc:  # already started; _commit_event would refuse event_index 0 anyway
        raise HTTPException(status_code=409, detail=f"document {document_id} already exists") from exc
    except Exception as exc:
        logger.warning(f"[Etch] Assent claim of {document_id} for {owner} failed: {exc!r}")
        raise HTTPException(status_code=503, detail="Database unavailable") from exc


@assent_router.post("/v1/assent/email-hash", summary="The salted hash Etch stores for an email (anonymous)")
async def get_email_hash(body: EmailHashRequest, request: Request) -> EmailHashResponse:
    """What a new event stores in place of this email. A passkey statement names this hash, never the email,
    and a sender uses it to recognise their approver's signature.

    Anyone can ask, so this is a guessing oracle for the hashes on the chain; the tight per-IP limit (the same as
    for new documents) is what keeps guessing slow."""
    _check_email_hash_rate(request)
    return EmailHashResponse(email_hash=_email_hash_or_503(body.email))


async def _commit_event(event: AssentEvent) -> AssentReceipt:
    """Check ``event_index``, append the leaf and save its row. Run only under the namespace's write lock."""
    # Read the document's existing events (at most MAX_EVENTS_PER_DOCUMENT) and
    # enforce three invariants in one pass:
    #   * no event after "finalized"     → a finished document stays finished
    #   * event_index == existing_count  → monotonic, no document_id squatting
    #   * existing_count < MAX_EVENTS    → blast-radius ceiling
    try:
        async with get_session() as session:
            existing = await session.execute(
                select(RecordEntry.metadata_json).where(
                    RecordEntry.namespace_id == ASSENT_NAMESPACE_ID,
                    RecordEntry.external_id == event.document_id,
                )
            )
            existing_events = [_stored_event(row) for row in existing.all()]
        existing_count = len(existing_events)

        if any(e.get("event_type") == "finalized" for e in existing_events):
            raise HTTPException(
                status_code=409,
                detail=f"document {event.document_id} is finalized and accepts no further events",
            )
        if existing_count >= MAX_EVENTS_PER_DOCUMENT:
            raise HTTPException(
                status_code=409,
                detail=f"document {event.document_id} exceeds {MAX_EVENTS_PER_DOCUMENT} events",
            )
        if event.event_index != existing_count:
            raise HTTPException(
                status_code=409,
                detail=(
                    f"event_index {event.event_index} does not match expected "
                    f"{existing_count} for document {event.document_id}"
                ),
            )
    except HTTPException:
        raise
    except Exception as exc:
        logger.warning(f"[Etch] assent count check failed: {exc}")
        raise HTTPException(status_code=503, detail="Database unavailable")

    stored_event = event.model_dump(exclude_none=True)
    payload = {
        "record_hash": event.document_hash,
        "record_type": "assent.event",
        "external_id": event.document_id,
        "namespace": ASSENT_NAMESPACE_ID,
        # Without this the leaf covers the PDF but not who signed it: the signer lives only in metadata_json.
        "event_sha256": hashlib.sha256(_committed_event(stored_event).encode()).hexdigest(),
        "registered_at": time.time(),
    }
    if event.scan_commitment is not None:
        payload["scan_commitment"] = event.scan_commitment

    manager = get_chain_manager()
    chain = await manager.get_chain(ASSENT_NAMESPACE_ID)
    entry = chain.append(
        action_type="record_commit",
        payload=payload,
        specialist="etch",
        agent_id=event.document_hash,
    )

    rec_id = generate_record_id()
    metadata = {"event": stored_event}  # nothing about the sender: the chain never deletes a row

    try:
        # a cancelled save must not leave its leaf behind either
        with manager.rollback_on_failure(ASSENT_NAMESPACE_ID, chain, entry):
            async with get_session() as session:
                session.add(RecordEntry(
                    record_id=rec_id,
                    namespace_id=ASSENT_NAMESPACE_ID,
                    leaf_index=entry.leaf_index,
                    leaf_hash=entry.leaf_hash,
                    mmr_root=entry.mmr_root,
                    chain_depth=entry.leaf_index + 1,
                    payload_hash=entry.payload_hash,
                    record_type="assent.event",
                    external_id=event.document_id,
                    record_hash=event.document_hash,
                    metadata_json=json.dumps(metadata),
                    created_at_exact=entry.created_at,
                    payload_json=entry.payload_json,
                ))
    except Exception as exc:
        logger.warning(f"[Etch] Assent persist failed, leaf {entry.leaf_index} taken back: {exc!r}")
        raise HTTPException(status_code=503, detail="Database unavailable") from exc

    logger.info(
        f"[Etch] Assent event {event.event_type} for {event.document_id} "
        f"committed to {ASSENT_NAMESPACE_ID} chain_pos={entry.leaf_index}"
    )

    return AssentReceipt(
        id=rec_id,
        document_id=event.document_id,
        event_type=event.event_type,
        event_index=event.event_index,
        document_hash=event.document_hash,
        parent_hash=event.parent_hash,
        leaf_hash=entry.leaf_hash,
        mmr_root=entry.mmr_root,
        chain_position=entry.leaf_index,
        server_timestamp=entry.created_at,
        client_timestamp=event.timestamp,
        verification_url=f"/verify/{rec_id}",
        signer=event.signer,
        location=event.location,
        scan_commitment=event.scan_commitment,
    )


@assent_router.get(
    "/v1/assent/chain/{document_id}",
    summary="Fetch the event chain for a document (public)",
)
async def get_document_chain(document_id: str) -> AssentChainResponse:
    """
    Return every event recorded for ``document_id`` in ``assent/public``, ordered
    by chain position. Anyone with the document ID can read this.
    """
    try:
        async with get_session() as session:
            result = await session.execute(
                select(RecordEntry)
                .where(
                    RecordEntry.namespace_id == ASSENT_NAMESPACE_ID,
                    RecordEntry.external_id == document_id,
                )
                .order_by(RecordEntry.leaf_index.asc())
            )
            rows = list(result.scalars().all())
    except Exception as exc:
        logger.warning(f"[Etch] assent chain lookup failed: {exc}")
        raise HTTPException(status_code=503, detail="Database unavailable")

    if not rows:
        raise HTTPException(status_code=404, detail=f"no events found for document {document_id}")

    receipts = [_event_to_receipt(r) for r in rows]

    # Chain integrity: every stored event is the one its leaf committed to, and
    # parent_hash[N] equals document_hash[N-1]
    chain_intact = all(_event_matches_chain(r) for r in rows)
    for i, receipt in enumerate(receipts):
        if receipt.event_index != i:
            chain_intact = False
            break
        if i == 0 and receipt.parent_hash is not None:
            chain_intact = False
            break
        if i > 0 and receipt.parent_hash != receipts[i - 1].document_hash:
            chain_intact = False
            break

    return AssentChainResponse(
        document_id=document_id,
        events=receipts,
        event_count=len(receipts),
        chain_intact=chain_intact,
    )


@assent_router.get(
    "/v1/assent/records/{record_id}",
    summary="Fetch a single assent receipt by ID (public)",
)
async def get_assent_record(record_id: str) -> AssentReceipt:
    try:
        async with get_session() as session:
            result = await session.execute(
                select(RecordEntry).where(
                    RecordEntry.record_id == record_id,
                    RecordEntry.namespace_id == ASSENT_NAMESPACE_ID,
                )
            )
            record = result.scalar_one_or_none()
    except Exception as exc:
        logger.warning(f"[Etch] assent record lookup failed: {exc}")
        raise HTTPException(status_code=503, detail="Database unavailable")

    if record is None:
        raise HTTPException(status_code=404, detail=f"record {record_id} not found")

    return _event_to_receipt(record)


@assent_router.get(
    "/v1/assent/records/{record_id}/proof",
    summary="Self-contained inclusion proof for a public assent record",
)
async def get_assent_proof(record_id: str) -> AssentInclusionProof:
    """Return an inclusion proof. The caller can recompute ``leaf_hash`` and
    ``mmr_root`` locally — see ``verification_steps`` — which shows Etch's
    records agree."""
    try:
        async with get_session() as session:
            result = await session.execute(
                select(RecordEntry).where(
                    RecordEntry.record_id == record_id,
                    RecordEntry.namespace_id == ASSENT_NAMESPACE_ID,
                )
            )
            record = result.scalar_one_or_none()
            if record is None:
                raise HTTPException(status_code=404, detail=f"record {record_id} not found")

            prev = await session.execute(
                select(RecordEntry).where(
                    RecordEntry.namespace_id == ASSENT_NAMESPACE_ID,
                    RecordEntry.leaf_index == record.leaf_index - 1,
                )
            )
            prev_record = prev.scalar_one_or_none()
    except HTTPException:
        raise
    except Exception as exc:
        logger.warning(f"[Etch] assent proof lookup failed: {exc}")
        raise HTTPException(status_code=503, detail="Database unavailable")

    prev_root = prev_record.mmr_root if prev_record else "0" * 64
    ts = record.created_at_exact or record.created_at.timestamp()

    return AssentInclusionProof(
        record_id=record_id,
        leaf_index=record.leaf_index,
        leaf_hash=record.leaf_hash,
        mmr_root=record.mmr_root,
        prev_root=prev_root,
        payload_hash=record.payload_hash,
        timestamp=ts,
        payload_json=record.payload_json,
        event_json=(_committed_event(_stored_event(record))
                    if record.payload_json and "event_sha256" in json.loads(record.payload_json) else None),
        verification_steps=ASSENT_VERIFICATION_STEPS,
    )


@assent_router.get(
    "/v1/assent/verify",
    summary="Find public assent events by document hash",
)
async def verify_by_hash(
    hash: str = Query(
        ...,
        description="SHA-256 hex (64 chars) of the PDF bytes to look up",
        min_length=64,
        max_length=64,
    ),
) -> AssentVerifyResponse:
    """Look up every ``assent/public`` event whose ``document_hash`` matches.

    This is the endpoint the recipient-side "verify" flow needs: given just the
    PDF bytes, hash them in the browser and call this to discover whether (and
    when, and by whom) the document was signed with Etch Assent.

    A 404 is returned if no events match — the frontend uses that to render the
    tamper/not-signed banner from the spec's anti-tamper UX.
    """
    _validate_hex(hash, "hash")

    try:
        async with get_session() as session:
            result = await session.execute(
                select(RecordEntry)
                .where(
                    RecordEntry.namespace_id == ASSENT_NAMESPACE_ID,
                    RecordEntry.record_hash == hash,
                )
                .order_by(RecordEntry.leaf_index.asc())
            )
            rows = list(result.scalars().all())
    except Exception as exc:
        logger.warning(f"[Etch] verify-by-hash lookup failed: {exc}")
        raise HTTPException(status_code=503, detail="Database unavailable")

    if not rows:
        raise HTTPException(
            status_code=404,
            detail="hash not found in Etch Assent chain",
        )

    receipts = [_event_to_receipt(r) for r in rows]
    # Deduplicate document_ids while preserving first-seen order.
    seen: dict[str, bool] = {}
    for r in receipts:
        if r.document_id and r.document_id not in seen:
            seen[r.document_id] = True

    return AssentVerifyResponse(
        hash=hash,
        match_count=len(receipts),
        document_ids=list(seen.keys()),
        events=receipts,
    )


# ---------------------------------------------------------------------------
# Internals
# ---------------------------------------------------------------------------

__all__ = [
    "ASSENT_NAMESPACE_ID",
    "ASSENT_NAMESPACE_NAME",
    "_limiter",
    "assent_router",
    "clear_stored_ip_hashes",
    "ensure_assent_namespace",
]
