"""Tests for the Etch Assent document store (/v1/assent/document/*)."""
from __future__ import annotations

import os
from pathlib import Path

import httpx
import pytest

# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------

@pytest.fixture
async def http(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    # Route writes to a temp dir so tests don't touch /var/etch.
    monkeypatch.setenv("ETCH_ASSENT_DOC_DIR", str(tmp_path / "docs"))

    # assent_docs_api caches DOC_DIR at import time, so we re-import it after
    # setting the env var.
    import importlib

    import etch.assent_docs_api as mod
    importlib.reload(mod)

    # Reload the server so the reloaded router binds correctly.
    import etch.server as server_mod
    importlib.reload(server_mod)

    mod._upload_limiter.reset()

    # In-memory SQLite for the other routers so their tables exist during app lifespan.
    from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

    import etch.chain as chain_module
    import etch.chain_manager as cm_module
    import etch.db as db_module

    engine = create_async_engine("sqlite+aiosqlite://", echo=False)
    session_maker = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
    orig = {
        "sm": db_module._session_maker,
        "eng": db_module._engine,
        "chain": chain_module._global_chain,
        "mgr": cm_module._manager,
    }
    db_module._session_maker = session_maker
    db_module._engine = engine
    chain_module._global_chain = None
    cm_module._manager = None

    from etch.models import Base
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

    transport = httpx.ASGITransport(app=server_mod.app)
    client = httpx.AsyncClient(transport=transport, base_url="http://testserver")
    yield client, mod
    await client.aclose()

    db_module._session_maker = orig["sm"]
    db_module._engine = orig["eng"]
    chain_module._global_chain = orig["chain"]
    cm_module._manager = orig["mgr"]


# ---------------------------------------------------------------------------
# POST /v1/assent/document
# ---------------------------------------------------------------------------

class TestUpload:
    async def test_upload_roundtrip(self, http):
        client, _ = http
        ciphertext = os.urandom(4096)
        res = await client.post(
            "/v1/assent/document",
            content=ciphertext,
            headers={"Content-Type": "application/octet-stream"},
        )
        assert res.status_code == 200
        body = res.json()
        assert body["object"] == "assent.document"
        assert body["size"] == len(ciphertext)
        assert isinstance(body["write_token"], str) and len(body["write_token"]) >= 32
        doc_id = body["document_id"]
        assert len(doc_id) >= 16

        got = await client.get(f"/v1/assent/document/{doc_id}")
        assert got.status_code == 200
        assert got.content == ciphertext
        assert got.headers["content-type"] == "application/octet-stream"

    async def test_each_upload_gets_a_fresh_token(self, http):
        client, _ = http
        first = (await client.post("/v1/assent/document", content=b"a")).json()
        second = (await client.post("/v1/assent/document", content=b"b")).json()
        assert first["write_token"] != second["write_token"]
        assert first["document_id"] != second["document_id"]

    async def test_empty_body_rejected(self, http):
        client, _ = http
        res = await client.post("/v1/assent/document", content=b"")
        assert res.status_code == 422

    async def test_oversize_rejected(self, http):
        client, mod = http
        big = b"x" * (mod.MAX_DOCUMENT_BYTES + 1)
        res = await client.post("/v1/assent/document", content=big)
        assert res.status_code == 413

    async def test_oversize_stream_refused_while_reading(self, http):
        """No Content-Length (chunked): the read stops just past the cap."""
        client, mod = http
        chunk = b"x" * (1024 * 1024)
        sent = 0

        async def body():
            nonlocal sent
            for _ in range(64):  # 64 MB offered
                sent += len(chunk)
                yield chunk

        res = await client.post("/v1/assent/document", content=body())
        assert res.status_code == 413
        assert sent <= mod.MAX_DOCUMENT_BYTES + len(chunk)
        assert not mod.DOC_DIR.exists() or not any(mod.DOC_DIR.iterdir())

    async def test_oversize_content_length_refused_before_reading(self, http):
        client, mod = http
        read = 0

        async def body():
            nonlocal read
            read += 1
            yield b"x"

        res = await client.post(
            "/v1/assent/document",
            content=body(),
            headers={"Content-Length": str(mod.MAX_DOCUMENT_BYTES + 1)},
        )
        assert res.status_code == 413
        assert read == 0

    async def test_body_at_cap_accepted(self, http):
        client, mod = http
        res = await client.post("/v1/assent/document", content=b"x" * mod.MAX_DOCUMENT_BYTES)
        assert res.status_code == 200
        assert res.json()["size"] == mod.MAX_DOCUMENT_BYTES

    async def test_rate_limit(self, http):
        client, mod = http
        for _ in range(mod.UPLOAD_MAX_REQUESTS):
            r = await client.post("/v1/assent/document", content=b"abc")
            assert r.status_code == 200
        over = await client.post("/v1/assent/document", content=b"abc")
        assert over.status_code == 429
        assert over.headers.get("retry-after") == str(mod.UPLOAD_WINDOW_SECONDS)


# ---------------------------------------------------------------------------
# GET / HEAD / PUT
# ---------------------------------------------------------------------------

class TestLookup:
    async def test_unknown_id_404(self, http):
        client, _ = http
        res = await client.get("/v1/assent/document/nope_does_not_exist")
        assert res.status_code == 404

    async def test_head_200_then_404(self, http):
        client, _ = http
        upload = await client.post("/v1/assent/document", content=b"hello")
        doc_id = upload.json()["document_id"]
        head = await client.head(f"/v1/assent/document/{doc_id}")
        assert head.status_code == 200
        assert head.headers["content-length"] == "5"

        missing = await client.head("/v1/assent/document/does-not-exist")
        assert missing.status_code == 404

    async def test_path_traversal_rejected(self, http):
        client, _ = http
        # `../` is not valid in our token alphabet. The router should 400 (or
        # 404 from the route matcher before we even check). Either is fine as
        # long as nothing escapes the doc dir.
        res = await client.get("/v1/assent/document/..%2Fetc%2Fpasswd")
        assert res.status_code in (400, 404)

    async def test_put_replaces(self, http):
        client, _ = http
        orig = os.urandom(1024)
        signed = os.urandom(1200)
        upload = await client.post("/v1/assent/document", content=orig)
        body = upload.json()
        doc_id = body["document_id"]
        token = body["write_token"]

        replaced = await client.put(
            f"/v1/assent/document/{doc_id}",
            content=signed,
            headers={"X-Assent-Write-Token": token},
        )
        assert replaced.status_code == 204

        got = await client.get(f"/v1/assent/document/{doc_id}")
        assert got.content == signed

    async def test_put_unknown_id_404(self, http):
        client, _ = http
        # 404 beats 403 here — we check doc existence before the token.
        res = await client.put(
            "/v1/assent/document/unknown123",
            content=b"whatever",
            headers={"X-Assent-Write-Token": "irrelevant"},
        )
        assert res.status_code == 404

    async def test_put_without_token_rejected(self, http):
        client, _ = http
        upload = await client.post("/v1/assent/document", content=b"orig")
        doc_id = upload.json()["document_id"]
        res = await client.put(
            f"/v1/assent/document/{doc_id}",
            content=b"replacement",
        )
        assert res.status_code == 403

    async def test_put_with_wrong_token_rejected(self, http):
        client, _ = http
        upload = await client.post("/v1/assent/document", content=b"orig")
        doc_id = upload.json()["document_id"]
        res = await client.put(
            f"/v1/assent/document/{doc_id}",
            content=b"replacement",
            headers={"X-Assent-Write-Token": "not-the-real-token"},
        )
        assert res.status_code == 403

        # Original bytes untouched — reject before write.
        got = await client.get(f"/v1/assent/document/{doc_id}")
        assert got.content == b"orig"

    async def test_put_tokens_are_isolated_per_document(self, http):
        client, _ = http
        a = (await client.post("/v1/assent/document", content=b"a")).json()
        b = (await client.post("/v1/assent/document", content=b"b")).json()
        # Cross-apply: present B's token against A's doc. Must be rejected —
        # otherwise any uploader could overwrite anyone else's document.
        res = await client.put(
            f"/v1/assent/document/{a['document_id']}",
            content=b"tampered",
            headers={"X-Assent-Write-Token": b["write_token"]},
        )
        assert res.status_code == 403


# ---------------------------------------------------------------------------
# 30-day expiry (etch.assent_expire)
# ---------------------------------------------------------------------------

class TestExpiry:
    @staticmethod
    async def _upload(client) -> dict:
        res = await client.post("/v1/assent/document", content=os.urandom(256))
        assert res.status_code == 200
        return res.json()

    @staticmethod
    def _age(mod, doc_id: str, days: float) -> None:
        import time
        then = time.time() - days * 86400
        for p in (mod._doc_path(doc_id), mod._token_path(doc_id)):
            os.utime(p, (then, then))

    async def test_deletes_documents_older_than_30_days(self, http):
        from etch.assent_expire import expire_documents
        client, mod = http
        old, young = await self._upload(client), await self._upload(client)
        self._age(mod, old["document_id"], 31)
        self._age(mod, young["document_id"], 29)

        assert expire_documents() == [old["document_id"]]
        assert (await client.get(f"/v1/assent/document/{old['document_id']}")).status_code == 404
        assert not mod._token_path(old["document_id"]).exists()
        assert (await client.get(f"/v1/assent/document/{young['document_id']}")).status_code == 200

    async def test_clock_runs_from_upload_not_signing(self, http):
        from etch.assent_expire import expire_documents
        client, mod = http
        doc = await self._upload(client)
        self._age(mod, doc["document_id"], 31)
        res = await client.put(
            f"/v1/assent/document/{doc['document_id']}",
            content=os.urandom(256),
            headers={"X-Assent-Write-Token": doc["write_token"]},
        )
        assert res.status_code == 204  # signed copy written today

        assert expire_documents() == [doc["document_id"]]
        assert not mod._doc_path(doc["document_id"]).exists()

    async def test_dry_run_deletes_nothing(self, http):
        from etch.assent_expire import expire_documents
        client, mod = http
        doc = await self._upload(client)
        self._age(mod, doc["document_id"], 31)

        assert expire_documents(dry_run=True) == [doc["document_id"]]
        assert mod._doc_path(doc["document_id"]).exists()

    async def test_old_orphan_sidecars_go_too(self, http):
        import time

        from etch.assent_expire import expire_documents
        _, mod = http
        mod.DOC_DIR.mkdir(parents=True, exist_ok=True)
        then = time.time() - 31 * 86400
        stale, fresh = mod.DOC_DIR / "gone.partial", mod.DOC_DIR / "busy.partial"
        for p in (stale, fresh):
            p.write_bytes(b"x")
        os.utime(stale, (then, then))

        expire_documents()
        assert not stale.exists()
        assert fresh.exists()

    def test_missing_store_is_a_no_op(self, tmp_path, monkeypatch):
        import etch.assent_docs_api as mod
        from etch.assent_expire import expire_documents
        monkeypatch.setattr(mod, "DOC_DIR", tmp_path / "absent")
        assert expire_documents() == []
