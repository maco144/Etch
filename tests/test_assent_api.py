"""Tests for the public, anonymous Etch Assent API (/v1/assent/*)."""
from __future__ import annotations

import asyncio
import contextlib
import hashlib
import json

import httpx
import pytest

from etch.assent_api import email_hash

# ---------------------------------------------------------------------------
# Fixtures — mirror the pattern used in test_records_api.py
# ---------------------------------------------------------------------------

def _make_app():
    from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

    import etch.chain as chain_module
    import etch.chain_manager as cm_module
    import etch.db as db_module

    engine = create_async_engine("sqlite+aiosqlite://", echo=False)
    session_maker = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)

    orig_session_maker = db_module._session_maker
    orig_engine = db_module._engine
    db_module._session_maker = session_maker
    db_module._engine = engine

    orig_chain = chain_module._global_chain
    chain_module._global_chain = None

    orig_manager = cm_module._manager
    cm_module._manager = None

    from etch.server import app

    return app, engine, {
        "db_module": db_module,
        "chain_module": chain_module,
        "cm_module": cm_module,
        "orig_session_maker": orig_session_maker,
        "orig_engine": orig_engine,
        "orig_chain": orig_chain,
        "orig_manager": orig_manager,
    }


@pytest.fixture
async def http():
    app, engine, originals = _make_app()

    from etch.assent_api import _email_hash_limiter, _followon_limiter, _limiter, ensure_assent_namespace
    from etch.models import Base
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    await ensure_assent_namespace()
    _limiter.reset()
    _followon_limiter.reset()
    _email_hash_limiter.reset()

    transport = httpx.ASGITransport(app=app)
    client = httpx.AsyncClient(transport=transport, base_url="http://testserver")
    yield client
    await client.aclose()

    originals["db_module"]._session_maker = originals["orig_session_maker"]
    originals["db_module"]._engine = originals["orig_engine"]
    originals["chain_module"]._global_chain = originals["orig_chain"]
    originals["cm_module"]._manager = originals["orig_manager"]


def _sha(s: str) -> str:
    return hashlib.sha256(s.encode()).hexdigest()


def _event(**overrides):
    base = {
        "kind": "assent.event",
        "schema_version": 1,
        "document_id": "doc_abc123",
        "event_type": "created",
        "document_hash": _sha("pdf-v0"),
        "parent_hash": None,
        "event_index": 0,
        "timestamp": "2026-04-21T00:00:00Z",
    }
    base.update(overrides)
    return base


# ---------------------------------------------------------------------------
# POST /v1/assent/stamp
# ---------------------------------------------------------------------------

class TestStamp:
    async def test_accepts_anonymous_create(self, http: httpx.AsyncClient):
        res = await http.post("/v1/assent/stamp", json=_event())
        assert res.status_code == 200
        body = res.json()
        assert body["id"].startswith("rec_")
        assert body["event_index"] == 0
        assert body["namespace"] == "assent/public"
        assert body["parent_hash"] is None
        assert body["verification_url"].endswith(body["id"])

    async def test_parent_hash_required_for_later_events(self, http: httpx.AsyncClient):
        res = await http.post("/v1/assent/stamp", json=_event(event_index=1, parent_hash=None))
        assert res.status_code == 422
        assert "parent_hash" in res.text

    async def test_rejects_parent_on_first_event(self, http: httpx.AsyncClient):
        res = await http.post(
            "/v1/assent/stamp",
            json=_event(parent_hash=_sha("anything")),
        )
        assert res.status_code == 422

    async def test_rejects_bad_event_type(self, http: httpx.AsyncClient):
        res = await http.post("/v1/assent/stamp", json=_event(event_type="bogus"))
        assert res.status_code == 422

    async def test_concurrent_stamps_for_one_index_admit_exactly_one(self, http: httpx.AsyncClient):
        results = await asyncio.gather(*(http.post("/v1/assent/stamp", json=_event()) for _ in range(8)))
        assert sorted(r.status_code for r in results) == [200] + [409] * 7
        chain = (await http.get("/v1/assent/chain/doc_abc123")).json()
        assert [e["event_index"] for e in chain["events"]] == [0]
        assert chain["chain_intact"] is True

    @pytest.mark.parametrize("failure", [RuntimeError("db down"), asyncio.CancelledError()])
    async def test_a_failed_save_leaves_no_leaf(self, http: httpx.AsyncClient, monkeypatch, failure):
        from etch import assent_api
        first = (await http.post("/v1/assent/stamp", json=_event(document_id="doc_first"))).json()

        real_session = assent_api.get_session

        @contextlib.asynccontextmanager
        async def failing_on_save():
            async with real_session() as session:
                def add(row):
                    raise failure
                session.add = add
                yield session
        monkeypatch.setattr(assent_api, "get_session", failing_on_save)
        if isinstance(failure, asyncio.CancelledError):
            with pytest.raises(asyncio.CancelledError):
                await assent_api._commit_event(assent_api.AssentEvent(**_event()))
        else:
            assert (await http.post("/v1/assent/stamp", json=_event())).status_code == 503
        monkeypatch.setattr(assent_api, "get_session", real_session)

        res = await http.post("/v1/assent/stamp", json=_event())
        assert res.status_code == 200
        rec = res.json()
        assert rec["chain_position"] == first["chain_position"] + 1
        proof = (await http.get(f"/v1/assent/records/{rec['id']}/proof")).json()
        assert proof["prev_root"] == first["mmr_root"]
        leaf = _sha(f"{proof['prev_root']}:record_commit:{proof['payload_hash']}:{proof['timestamp']}")
        assert leaf == proof["leaf_hash"]

    async def test_accepts_uploaded_event_type(self, http: httpx.AsyncClient):
        # `uploaded` is the sender-side event for the send-to-sign flow; it
        # binds the plaintext hash the sender held to the ciphertext the
        # server stores. A recipient's `created` references it as parent.
        uploaded_hash = _sha("plaintext-sender-view")
        uploaded = await http.post(
            "/v1/assent/stamp",
            json=_event(
                document_id="doc_v2_flow",
                event_type="uploaded",
                document_hash=uploaded_hash,
            ),
        )
        assert uploaded.status_code == 200
        assert uploaded.json()["event_type"] == "uploaded"

        # Recipient stitches `created` onto the uploaded event — index 1, and
        # parent_hash must reference the uploaded event's document_hash so the
        # chain-integrity check walks cleanly.
        created = await http.post(
            "/v1/assent/stamp",
            json=_event(
                document_id="doc_v2_flow",
                event_type="created",
                document_hash=uploaded_hash,
                parent_hash=uploaded_hash,
                event_index=1,
            ),
        )
        assert created.status_code == 200, created.text

        chain = await http.get("/v1/assent/chain/doc_v2_flow")
        assert chain.status_code == 200
        body = chain.json()
        assert body["event_count"] == 2
        assert body["chain_intact"] is True
        assert [e["event_type"] for e in body["events"]] == ["uploaded", "created"]

    async def test_rejects_bad_hash(self, http: httpx.AsyncClient):
        res = await http.post(
            "/v1/assent/stamp",
            json=_event(document_hash="not-a-hash"),
        )
        assert res.status_code == 422

    async def test_accepts_scanned_opener_with_commitment(self, http: httpx.AsyncClient):
        c = _sha("manifest")
        res = await http.post("/v1/assent/stamp", json=_event(event_type="scanned", scan_commitment=c))
        assert res.status_code == 200
        assert res.json()["scan_commitment"] == c
        chain = (await http.get("/v1/assent/chain/doc_abc123")).json()
        assert chain["events"][0]["scan_commitment"] == c

    async def test_scanned_only_at_index_zero(self, http: httpx.AsyncClient):
        await http.post("/v1/assent/stamp", json=_event())
        res = await http.post(
            "/v1/assent/stamp",
            json=_event(event_type="scanned", event_index=1, parent_hash=_sha("pdf-v0"), document_hash=_sha("x")),
        )
        assert res.status_code == 422

    async def test_rejects_bad_scan_commitment(self, http: httpx.AsyncClient):
        res = await http.post("/v1/assent/stamp", json=_event(event_type="scanned", scan_commitment="nothex"))
        assert res.status_code == 422

    async def test_commitment_is_bound_into_chain_payload(self, http: httpx.AsyncClient):
        c = _sha("manifest")
        rec = (await http.post("/v1/assent/stamp", json=_event(event_type="scanned", scan_commitment=c))).json()
        proof = (await http.get(f"/v1/assent/records/{rec['id']}/proof")).json()
        assert json.loads(proof["payload_json"])["scan_commitment"] == c

    async def test_payload_unchanged_without_commitment(self, http: httpx.AsyncClient):
        rec = (await http.post("/v1/assent/stamp", json=_event())).json()
        proof = (await http.get(f"/v1/assent/records/{rec['id']}/proof")).json()
        assert "scan_commitment" not in json.loads(proof["payload_json"])

    async def test_signer_and_location_roundtrip(self, http: httpx.AsyncClient):
        # Bare-create first event (first event cannot carry a signer/location).
        h0 = _sha("pdfv0")
        h1 = _sha("pdfv1")
        await http.post("/v1/assent/stamp", json=_event(document_hash=h0))

        signer = {"method": "webauthn", "credential_id": "abc", "email": "a@b.co"}
        loc = {"page": 1, "x": 12, "y": 34, "width": 200, "height": 60}
        res = await http.post(
            "/v1/assent/stamp",
            json=_event(
                event_type="signed",
                document_hash=h1,
                parent_hash=h0,
                event_index=1,
                signer=signer,
                location=loc,
            ),
        )
        assert res.status_code == 200
        body = res.json()
        assert body["signer"] == {"method": "webauthn", "credential_id": "abc", "email_hash": email_hash("a@b.co")}
        assert body["location"] == loc

        # Chain read-back also carries signer/location on the signed event.
        chain = (await http.get("/v1/assent/chain/doc_abc123")).json()
        signed = next(e for e in chain["events"] if e["event_type"] == "signed")
        assert signed["signer"]["credential_id"] == "abc"
        assert signed["location"]["page"] == 1

    async def test_chain_links_parent_to_previous(self, http: httpx.AsyncClient):
        h0 = _sha("pdf-v0")
        h1 = _sha("pdf-v1")
        r0 = await http.post("/v1/assent/stamp", json=_event(document_hash=h0))
        assert r0.status_code == 200
        r1 = await http.post(
            "/v1/assent/stamp",
            json=_event(
                event_type="signed",
                document_hash=h1,
                parent_hash=h0,
                event_index=1,
                signer={"method": "drawn", "name": "Alice"},
                location={"page": 1, "x": 10, "y": 20, "width": 200, "height": 60},
            ),
        )
        assert r1.status_code == 200

        chain = await http.get("/v1/assent/chain/doc_abc123")
        assert chain.status_code == 200
        body = chain.json()
        assert body["event_count"] == 2
        assert body["chain_intact"] is True
        assert body["events"][0]["event_type"] == "created"
        assert body["events"][1]["event_type"] == "signed"
        assert body["events"][1]["parent_hash"] == h0

    async def test_chain_intact_false_when_parent_mismatches(self, http: httpx.AsyncClient):
        # Seed a created event, then submit a signed event whose parent_hash
        # does NOT equal the previous event's document_hash. The stamp itself
        # is accepted (the public endpoint only enforces structural rules) but
        # the chain integrity view must flag the break.
        h0 = _sha("v0")
        wrong_parent = _sha("tampered")
        h1 = _sha("v1")
        await http.post("/v1/assent/stamp", json=_event(document_hash=h0))
        res = await http.post(
            "/v1/assent/stamp",
            json=_event(
                event_type="signed",
                document_hash=h1,
                parent_hash=wrong_parent,
                event_index=1,
            ),
        )
        assert res.status_code == 200
        chain = await http.get("/v1/assent/chain/doc_abc123")
        assert chain.json()["chain_intact"] is False

    async def test_rate_limit_new_documents(self, http: httpx.AsyncClient):
        from etch.assent_api import NEW_DOCUMENTS_PER_WINDOW, RATE_LIMIT_WINDOW_SECONDS

        # Distinct documents so the per-document cap doesn't kick in first.
        for i in range(NEW_DOCUMENTS_PER_WINDOW):
            res = await http.post(
                "/v1/assent/stamp",
                json=_event(
                    document_id=f"doc_rate_{i}",
                    document_hash=_sha(f"v{i}"),
                ),
            )
            assert res.status_code == 200

        res = await http.post(
            "/v1/assent/stamp",
            json=_event(document_id="doc_rate_over", document_hash=_sha("last")),
        )
        assert res.status_code == 429
        # Well-behaved clients read Retry-After to back off cleanly.
        assert res.headers.get("retry-after") == str(RATE_LIMIT_WINDOW_SECONDS)
        assert "new documents" in res.json()["detail"]

    async def test_signing_a_long_form_does_not_spend_the_new_document_budget(self, http: httpx.AsyncClient):
        """A 12-page form with five signature lines is ~12 events; an office
        behind one NAT must be able to do several in an hour. Only a
        document's first event counts against the per-IP document budget."""
        from etch.assent_api import NEW_DOCUMENTS_PER_WINDOW

        for d in range(NEW_DOCUMENTS_PER_WINDOW):
            doc = f"doc_form_{d}"
            res = await http.post("/v1/assent/stamp", json=_event(document_id=doc, document_hash=_sha(f"{d}-0")))
            assert res.status_code == 200
            for i in range(1, 12):
                res = await http.post(
                    "/v1/assent/stamp",
                    json=_event(
                        document_id=doc,
                        event_type="signed" if i % 2 else "field_added",
                        document_hash=_sha(f"{d}-0"),
                        parent_hash=_sha(f"{d}-0"),
                        event_index=i,
                    ),
                )
                assert res.status_code == 200, (d, i, res.text)

    async def test_follow_on_events_have_a_flood_guard(self, http: httpx.AsyncClient, monkeypatch):
        from etch import assent_api

        monkeypatch.setattr(assent_api._followon_limiter, "_max", 3)
        res = await http.post("/v1/assent/stamp", json=_event())
        assert res.status_code == 200
        codes = []
        for i in range(1, 5):
            res = await http.post(
                "/v1/assent/stamp",
                json=_event(event_type="field_added", parent_hash=_sha("pdf-v0"), event_index=i),
            )
            codes.append(res.status_code)
        assert codes == [200, 200, 200, 429]
        assert "events" in res.json()["detail"]

    async def test_stamps_with_an_email_share_the_email_hash_limit(self, http: httpx.AsyncClient, monkeypatch):
        # Each receipt hands back the email's hash, so a stamp with an email is an email-hash lookup too.
        from etch import assent_api

        monkeypatch.setattr(assent_api._email_hash_limiter, "_max", 3)
        assert (await http.post("/v1/assent/stamp", json=_event())).status_code == 200
        assert (await http.post("/v1/assent/email-hash", json={"email": "0@x.co"})).status_code == 200

        def stamp(i: int, email: str | None) -> dict:
            signer = {"method": "drawn", **({"email": email} if email else {})}
            return _event(event_type="signed", parent_hash=_sha("pdf-v0"), event_index=i, signer=signer)

        codes = [(await http.post("/v1/assent/stamp", json=stamp(i, f"{i}@x.co"))).status_code for i in (1, 2)]
        assert codes == [200, 200]
        res = await http.post("/v1/assent/stamp", json=stamp(3, "3@x.co"))
        assert res.status_code == 429 and "email" in res.json()["detail"]
        assert (await http.post("/v1/assent/email-hash", json={"email": "4@x.co"})).status_code == 429
        # Stamps without an email keep today's limits, and the refused stamp never reached the chain.
        assert (await http.post("/v1/assent/stamp", json=stamp(3, None))).status_code == 200
        assert (await http.get("/v1/assent/chain/doc_abc123")).json()["event_count"] == 4

    async def test_event_index_must_match_existing_count(self, http: httpx.AsyncClient):
        # count=0 → the only valid event_index is 0; skipping ahead is rejected.
        res = await http.post(
            "/v1/assent/stamp",
            json=_event(event_index=5, parent_hash=_sha("fake")),
        )
        # Parent-hash invariant fires first with 422 for non-first events that
        # still carry a parent_hash but have no predecessor... actually this one
        # DOES carry a parent_hash so the invariant accepts; monotonicity
        # catches it with 409.
        assert res.status_code == 409
        assert "event_index" in res.text

    async def test_rejects_document_id_squatting(self, http: httpx.AsyncClient):
        # First created event claims document_id → second attempt at event_index=0
        # for the same document_id must be rejected.
        await http.post("/v1/assent/stamp", json=_event())
        res = await http.post(
            "/v1/assent/stamp",
            json=_event(document_hash=_sha("squat")),
        )
        assert res.status_code == 409
        assert "event_index 0" in res.text or "expected 1" in res.text

    async def test_finalized_document_accepts_no_further_events(self, http: httpx.AsyncClient):
        await http.post("/v1/assent/stamp", json=_event())
        res = await http.post("/v1/assent/stamp", json=_event(
            event_type="finalized", event_index=1, parent_hash=_sha("pdf-v0"), document_hash=_sha("pdf-v1"),
        ))
        assert res.status_code == 200

        for event_type in ("signed", "finalized"):
            res = await http.post("/v1/assent/stamp", json=_event(
                event_type=event_type, event_index=2, parent_hash=_sha("pdf-v1"), document_hash=_sha("pdf-v2"),
            ))
            assert res.status_code == 409, event_type
            assert "finalized" in res.json()["detail"]

        chain = (await http.get("/v1/assent/chain/doc_abc123")).json()
        assert [e["event_type"] for e in chain["events"]] == ["created", "finalized"]

    async def test_oversize_payload_rejected(self, http: httpx.AsyncClient):
        from etch.assent_api import MAX_PAYLOAD_BYTES

        big_blob = "x" * (MAX_PAYLOAD_BYTES + 1024)
        res = await http.post(
            "/v1/assent/stamp",
            json=_event(client_metadata={"junk": big_blob}),
        )
        assert res.status_code == 413


# ---------------------------------------------------------------------------
# GET /v1/assent/chain/{document_id}
# ---------------------------------------------------------------------------

class TestChainLookup:
    async def test_unknown_document_404(self, http: httpx.AsyncClient):
        res = await http.get("/v1/assent/chain/doc_does_not_exist")
        assert res.status_code == 404

    async def test_returns_ordered_events(self, http: httpx.AsyncClient):
        h0 = _sha("a")
        h1 = _sha("b")
        h2 = _sha("c")
        await http.post("/v1/assent/stamp", json=_event(document_hash=h0))
        await http.post(
            "/v1/assent/stamp",
            json=_event(
                event_type="field_added",
                document_hash=h0,
                parent_hash=h0,
                event_index=1,
                location={"page": 1, "x": 0, "y": 0, "width": 100, "height": 40},
            ),
        )
        await http.post(
            "/v1/assent/stamp",
            json=_event(
                event_type="signed",
                document_hash=h1,
                parent_hash=h0,
                event_index=2,
                signer={"method": "drawn"},
            ),
        )
        await http.post(
            "/v1/assent/stamp",
            json=_event(
                event_type="finalized",
                document_hash=h2,
                parent_hash=h1,
                event_index=3,
            ),
        )

        body = (await http.get("/v1/assent/chain/doc_abc123")).json()
        assert [e["event_index"] for e in body["events"]] == [0, 1, 2, 3]
        assert [e["event_type"] for e in body["events"]] == [
            "created",
            "field_added",
            "signed",
            "finalized",
        ]


class TestRecordLookup:
    async def test_fetch_single_record(self, http: httpx.AsyncClient):
        created = await http.post("/v1/assent/stamp", json=_event())
        rec_id = created.json()["id"]
        res = await http.get(f"/v1/assent/records/{rec_id}")
        assert res.status_code == 200
        assert res.json()["id"] == rec_id

    async def test_unknown_record_404(self, http: httpx.AsyncClient):
        res = await http.get("/v1/assent/records/rec_nope")
        assert res.status_code == 404


# ---------------------------------------------------------------------------
# GET /v1/assent/records/{record_id}/proof — public offline-verifiable proof
# ---------------------------------------------------------------------------

class TestPublicProof:
    async def test_proof_is_self_contained(self, http: httpx.AsyncClient):
        import hashlib as _h
        created = await http.post("/v1/assent/stamp", json=_event())
        rec_id = created.json()["id"]

        res = await http.get(f"/v1/assent/records/{rec_id}/proof")
        assert res.status_code == 200
        proof = res.json()

        # The proof should let us reconstruct leaf_hash and mmr_root using only
        # the formula published on the response — no server access needed.
        expected_leaf = _h.sha256(
            f"{proof['prev_root']}:record_commit:{proof['payload_hash']}:{proof['timestamp']}".encode()
        ).hexdigest()
        assert proof["leaf_hash"] == expected_leaf
        expected_root = _h.sha256(
            f"{proof['prev_root']}:{proof['leaf_hash']}".encode()
        ).hexdigest()
        assert proof["mmr_root"] == expected_root
        # First record: prev_root should be the chain genesis (64 zeros).
        assert proof["prev_root"] == "0" * 64
        assert proof["algorithm"] == "sha256"
        # payload_json binds the leaf to the document hash the event carried.
        assert _h.sha256(proof["payload_json"].encode()).hexdigest() == proof["payload_hash"]
        payload = json.loads(proof["payload_json"])
        assert payload["record_hash"] == _event()["document_hash"]
        assert payload["external_id"] == _event()["document_id"]

    async def test_proof_commits_to_the_signer_but_not_the_user_agent(self, http: httpx.AsyncClient):
        signer = {"method": "drawn", "name": "Zoë Ruiz", "email": "zoe@example.com"}
        await http.post("/v1/assent/stamp", json=_event())
        rec = (await http.post("/v1/assent/stamp", json=_event(
            event_type="signed", event_index=1, parent_hash=_event()["document_hash"], signer=signer,
            location={"page": 1, "x": 72.1, "y": 600, "width": 245.333333333, "height": 36},
            client_metadata={"user_agent": "SecretBrowser/1.0"}))).json()

        res = await http.get(f"/v1/assent/records/{rec['id']}/proof")
        proof = res.json()
        assert json.loads(proof["payload_json"])["event_sha256"] == _sha(proof["event_json"])
        event = json.loads(proof["event_json"])
        stored = {"method": "drawn", "name": "Zoë Ruiz", "email_hash": email_hash("zoe@example.com")}
        assert (event["signer"], event["event_type"], event["event_index"]) == (stored, "signed", 1)
        assert "zoe@example.com" not in res.text
        assert "SecretBrowser" not in res.text
        chain = await http.get("/v1/assent/chain/doc_abc123")
        assert chain.json()["chain_intact"] is True
        assert "SecretBrowser" not in chain.text

    async def test_a_signer_edited_in_the_database_breaks_the_chain(self, http: httpx.AsyncClient):
        from sqlalchemy import select

        from etch.db import get_session
        from etch.models import RecordEntry
        rec = (await http.post("/v1/assent/stamp", json=_event(
            event_type="signed", signer={"method": "drawn", "name": "Dana"}))).json()
        async with get_session() as session:
            row = (await session.execute(select(RecordEntry).where(RecordEntry.record_id == rec["id"]))).scalar_one()
            row.metadata_json = row.metadata_json.replace("Dana", "Mallory")
        assert (await http.get("/v1/assent/chain/doc_abc123")).json()["chain_intact"] is False
        proof = (await http.get(f"/v1/assent/records/{rec['id']}/proof")).json()
        assert json.loads(proof["payload_json"])["event_sha256"] != _sha(proof["event_json"])

    async def test_records_from_before_events_were_committed_still_read(self, http: httpx.AsyncClient):
        from sqlalchemy import select

        from etch.chain import canonical_payload
        from etch.db import get_session
        from etch.models import RecordEntry
        rec = (await http.post("/v1/assent/stamp", json=_event())).json()
        async with get_session() as session:
            row = (await session.execute(select(RecordEntry).where(RecordEntry.record_id == rec["id"]))).scalar_one()
            old = json.loads(row.payload_json)
            del old["event_sha256"]
            row.payload_json = canonical_payload(old)
            row.payload_hash = _sha(row.payload_json)
        assert (await http.get("/v1/assent/chain/doc_abc123")).json()["chain_intact"] is True
        assert (await http.get(f"/v1/assent/records/{rec['id']}/proof")).json()["event_json"] is None

    async def test_unknown_record_proof_404(self, http: httpx.AsyncClient):
        res = await http.get("/v1/assent/records/rec_nope/proof")
        assert res.status_code == 404


# ---------------------------------------------------------------------------
# Nothing derived from the client IP is stored
# ---------------------------------------------------------------------------

class TestNoClientIpStored:
    async def _row(self, record_id: str):
        from sqlalchemy import select

        from etch.db import get_session
        from etch.models import RecordEntry
        async with get_session() as session:
            return (await session.execute(select(RecordEntry).where(RecordEntry.record_id == record_id))).scalar_one()

    async def test_a_new_event_stores_only_the_event(self, http: httpx.AsyncClient):
        rec = (await http.post("/v1/assent/stamp", json=_event())).json()
        assert set(json.loads((await self._row(rec["id"])).metadata_json)) == {"event"}

    async def test_startup_clears_old_ip_hashes_and_leaves_the_chain_alone(self, http: httpx.AsyncClient):
        from sqlalchemy import update

        from etch.assent_api import clear_stored_ip_hashes
        from etch.db import get_session
        from etch.models import RecordEntry
        r0 = (await http.post("/v1/assent/stamp", json=_event(client_metadata={"ua": "UA"}))).json()
        r1 = (await http.post("/v1/assent/stamp", json=_event(
            event_type="signed", event_index=1, parent_hash=_sha("pdf-v0"), document_hash=_sha("pdf-v1"),
            signer={"method": "drawn", "name": "Dana"}))).json()
        before = {}
        async with get_session() as session:  # rows as written before this change
            for rec in (r0, r1):
                row = await self._row(rec["id"])
                meta = json.loads(row.metadata_json)
                old = json.dumps({"event": meta["event"], "ip_hash": "0123456789abcdef"})
                await session.execute(update(RecordEntry).where(RecordEntry.record_id == rec["id"])
                                      .values(metadata_json=old))
                before[rec["id"]] = meta["event"]
        proofs = {rid: (await http.get(f"/v1/assent/records/{rid}/proof")).json() for rid in before}
        assert (await http.get("/v1/assent/chain/doc_abc123")).json()["chain_intact"] is True

        assert await clear_stored_ip_hashes() == 2
        assert await clear_stored_ip_hashes() == 0

        for rid, event in before.items():
            meta = json.loads((await self._row(rid)).metadata_json)
            assert meta == {"event": event}
            assert (await http.get(f"/v1/assent/records/{rid}/proof")).json() == proofs[rid]
        assert (await http.get("/v1/assent/chain/doc_abc123")).json()["chain_intact"] is True

    async def test_an_unreadable_row_does_not_block_the_others(self, http: httpx.AsyncClient):
        from sqlalchemy import update

        from etch.assent_api import clear_stored_ip_hashes
        from etch.db import get_session
        from etch.models import RecordEntry
        good = (await http.post("/v1/assent/stamp", json=_event())).json()
        bad = (await http.post("/v1/assent/stamp", json=_event(document_id="doc_other"))).json()
        event = json.loads((await self._row(good["id"])).metadata_json)["event"]
        async with get_session() as session:
            await session.execute(update(RecordEntry).where(RecordEntry.record_id == good["id"]).values(
                metadata_json=json.dumps({"event": event, "ip_hash": "0123456789abcdef"})))
            await session.execute(update(RecordEntry).where(RecordEntry.record_id == bad["id"]).values(
                metadata_json='{"ip_hash": "0123456789abcdef", broken'))
        assert await clear_stored_ip_hashes() == 1
        assert json.loads((await self._row(good["id"])).metadata_json) == {"event": event}


# ---------------------------------------------------------------------------
# GET /v1/assent/verify?hash= — recipient-side verify-by-hash
# ---------------------------------------------------------------------------

class TestVerifyByHash:
    async def test_hash_match_returns_events(self, http: httpx.AsyncClient):
        h0 = _sha("pdf-original")
        h1 = _sha("pdf-signed")
        # Stamp a created → signed chain.
        await http.post("/v1/assent/stamp", json=_event(document_hash=h0))
        await http.post(
            "/v1/assent/stamp",
            json=_event(
                event_type="signed",
                document_hash=h1,
                parent_hash=h0,
                event_index=1,
                signer={"method": "webauthn", "email": "alice@example.com"},
            ),
        )

        # Query by the finalized hash — should surface the signed event and
        # point the caller back at the document_id.
        res = await http.get("/v1/assent/verify", params={"hash": h1})
        assert res.status_code == 200
        body = res.json()
        assert body["match_count"] == 1
        assert body["document_ids"] == ["doc_abc123"]
        assert body["events"][0]["event_type"] == "signed"
        assert body["events"][0]["signer"] == {"method": "webauthn", "email_hash": email_hash("alice@example.com")}

    async def test_unknown_hash_404(self, http: httpx.AsyncClient):
        unseen = _sha("never-signed")
        res = await http.get("/v1/assent/verify", params={"hash": unseen})
        assert res.status_code == 404
        assert "not found" in res.text.lower()

    async def test_rejects_bad_hash(self, http: httpx.AsyncClient):
        # Query param constraint kicks in: min_length=64, max_length=64.
        res = await http.get("/v1/assent/verify", params={"hash": "abc"})
        assert res.status_code == 422

    async def test_same_hash_across_documents(self, http: httpx.AsyncClient):
        # Two independent chains that happen to share a document_hash on the
        # created event (e.g. the same PDF uploaded twice). Verify should
        # surface both document_ids.
        shared = _sha("shared-pdf")
        await http.post(
            "/v1/assent/stamp",
            json=_event(document_id="doc_a", document_hash=shared),
        )
        await http.post(
            "/v1/assent/stamp",
            json=_event(document_id="doc_b", document_hash=shared),
        )
        res = await http.get("/v1/assent/verify", params={"hash": shared})
        assert res.status_code == 200
        body = res.json()
        assert set(body["document_ids"]) == {"doc_a", "doc_b"}
        assert body["match_count"] == 2


# ---------------------------------------------------------------------------
# Rate limiter memory: keys are raw client IPs, so they must not linger
# ---------------------------------------------------------------------------

class TestLimiterForgetsIdleClients:
    @pytest.fixture
    def clock(self, monkeypatch):
        from types import SimpleNamespace

        from etch import assent_api

        now = SimpleNamespace(t=1_000_000.0)
        monkeypatch.setattr(assent_api, "time", SimpleNamespace(time=lambda: now.t))
        return now

    def test_a_client_that_never_returns_is_swept(self, clock):
        from etch.assent_api import _SlidingWindowLimiter

        limiter = _SlidingWindowLimiter(window_seconds=60, max_requests=2)
        assert limiter.check("203.0.113.7")
        clock.t += 30
        assert limiter.check("198.51.100.1")
        clock.t += 31  # 203.0.113.7's window is now empty; 198.51.100.1's is not
        assert limiter.check("192.0.2.9")
        assert set(limiter._buckets) == {"198.51.100.1", "192.0.2.9"}

    def test_no_client_outlives_two_windows_of_silence(self, clock):
        from etch.assent_api import _SlidingWindowLimiter

        limiter = _SlidingWindowLimiter(window_seconds=60, max_requests=2)
        for i in range(50):
            assert limiter.check(f"10.0.0.{i}")
        clock.t += 121
        assert limiter.check("192.0.2.9")
        assert set(limiter._buckets) == {"192.0.2.9"}

    def test_a_returning_client_is_counted_afresh(self, clock):
        from etch.assent_api import _SlidingWindowLimiter

        limiter = _SlidingWindowLimiter(window_seconds=60, max_requests=2)
        assert limiter.check("203.0.113.7")
        assert limiter.check("203.0.113.7")
        assert not limiter.check("203.0.113.7")
        clock.t += 61
        assert limiter.check("203.0.113.7")
        assert len(limiter._buckets["203.0.113.7"]) == 1
