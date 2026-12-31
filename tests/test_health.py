"""/health answers 200 only when the database and the document folder both work, 503 otherwise."""
from __future__ import annotations

import importlib
import os
import re
import subprocess
import sys
from pathlib import Path

import httpx
import pytest
from sqlalchemy.ext.asyncio import create_async_engine


@pytest.fixture
async def http(tmp_path, monkeypatch):
    monkeypatch.setenv("ETCH_ASSENT_DOC_DIR", str(tmp_path / "docs"))
    import etch.assent_docs_api as docs_mod
    import etch.db as db_module
    importlib.reload(docs_mod)  # DOC_DIR is read at import time
    import etch.server as server_mod
    importlib.reload(server_mod)

    engine = create_async_engine("sqlite+aiosqlite://", echo=False)
    monkeypatch.setattr(db_module, "_engine", engine)
    docs_mod.DOC_DIR.mkdir()  # deployments provide the folder; /health never creates it
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=server_mod.app), base_url="http://t") as c:
        yield c, docs_mod, db_module
    await engine.dispose()


async def test_healthy(http):
    client, docs_mod, _ = http
    r = await client.get("/health")
    assert r.status_code == 200
    body = r.json()
    assert body["status"] == "ok"
    assert body["checks"] == {"database": "ok", "documents": "ok"}
    assert list(docs_mod.DOC_DIR.iterdir()) == []  # the probe file is cleaned up


async def test_database_down(http, tmp_path, monkeypatch):
    client, _, db_module = http
    # A file where the database's directory should be: SQLite cannot open it.
    (tmp_path / "blocker").write_text("")
    bad = create_async_engine(f"sqlite+aiosqlite:///{tmp_path}/blocker/etch.db")
    monkeypatch.setattr(db_module, "_engine", bad)
    r = await client.get("/health")
    assert r.status_code == 503
    assert r.json()["status"] == "unavailable"
    assert r.json()["checks"] == {"database": "fail", "documents": "ok"}
    await bad.dispose()


async def test_document_folder_unusable(http, monkeypatch, tmp_path):
    client, docs_mod, _ = http
    # A file where the folder should be: it can be neither created nor written.
    blocker = tmp_path / "not-a-dir"
    blocker.write_text("")
    monkeypatch.setattr(docs_mod, "DOC_DIR", blocker)
    r = await client.get("/health")
    assert r.status_code == 503
    assert r.json()["checks"] == {"database": "ok", "documents": "fail"}


async def test_missing_document_folder_is_not_created(http, monkeypatch, tmp_path):
    client, docs_mod, _ = http
    missing = tmp_path / "unmounted"
    monkeypatch.setattr(docs_mod, "DOC_DIR", missing)
    r = await client.get("/health")
    assert r.status_code == 503
    assert r.json()["checks"]["documents"] == "fail"
    assert not missing.exists()


async def test_stuck_document_probe_does_not_stack(http):
    client, docs_mod, _ = http
    docs_mod._store_check_running.acquire()  # as if an earlier probe hung on the disk
    try:
        r = await client.get("/health")
    finally:
        docs_mod._store_check_running.release()
    assert r.status_code == 503
    assert r.json()["checks"]["documents"] == "fail"


async def test_database_hang_times_out(http, monkeypatch):
    client, _, _ = http
    import asyncio

    import etch.server as server_mod

    async def hang():
        await asyncio.sleep(60)

    monkeypatch.setattr(server_mod, "ping", hang)
    monkeypatch.setattr(server_mod, "HEALTH_TIMEOUT_SECONDS", 0.05)
    r = await client.get("/health")
    assert r.status_code == 503
    assert r.json()["checks"]["database"] == "fail"


def test_assent_domain_routes_health_to_api():
    caddy = (Path(__file__).parent.parent / "deploy" / "Caddyfile.assent").read_text()
    assent_block = caddy.split("\nassent.to {", 1)[1]
    assert re.search(r"handle\s+/health\s*\{\s*reverse_proxy\s+etch:8100", assent_block)


def test_engine_checks_pooled_connections_before_use(tmp_path):
    # Without this the first request after a Postgres restart fails on a dead connection.
    # In a fresh process: other tests swap the module's engine. The flag is the same for every driver,
    # so SQLite checks it without asyncpg, which only the postgres extra installs.
    code = "from etch import db; assert db._engine.pool._pre_ping is True"
    env = {**os.environ, "ETCH_DATABASE_URL": f"sqlite+aiosqlite:///{tmp_path}/etch.db"}
    subprocess.run([sys.executable, "-c", code], check=True, env=env, cwd=Path(__file__).parent.parent)
