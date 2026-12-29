"""
Etch server — standalone FastAPI application.

Serves both the legacy /v1/proof API and the new /v1/records SoR API.

Usage:
    uvicorn etch.server:app --reload
    # or
    python -m etch.server
"""
from __future__ import annotations

import asyncio
import logging
import os
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.responses import JSONResponse

from . import __version__
from .api import router as proof_router
from .assent_api import assent_router, clear_stored_ip_hashes, ensure_assent_namespace
from .assent_docs_api import assent_docs_router, check_store_async
from .billing import run_sweep_loop
from .billing import settings as billing_settings
from .billing_api import billing_router
from .c2pa import c2pa_router
from .chain_manager import restore_global_chain
from .db import create_tables, ping
from .dooh_api import dooh_router
from .glyph_api import glyph_router
from .records_api import records_router
from .watermark_api import watermark_router

logger = logging.getLogger(__name__)


# deploy/etch-billing-alarms.sh reads lines in this format; tests/test_billing_alarms.py holds them together.
LOG_FORMAT = "%(asctime)s %(levelname)s %(name)s %(message)s"


def configure_logging() -> None:
    """
    Give the etch loggers a handler.

    Uvicorn configures only its own loggers, so without this every logger.info in
    this package is dropped — including the dedup line, which is the only trace a
    suppressed write leaves anywhere. Level via ETCH_LOG_LEVEL (default INFO).
    Skipped if the root logger already has handlers, so an embedding app keeps
    its own configuration.
    """
    level = os.getenv("ETCH_LOG_LEVEL", "INFO").upper()
    if not logging.getLogger().handlers:
        logging.basicConfig(
            level=level,
            format=LOG_FORMAT,
        )
    logging.getLogger("etch").setLevel(level)


configure_logging()


@asynccontextmanager
async def lifespan(app: FastAPI):
    """Create tables + bootstrap public namespaces on startup (dev convenience)."""
    await create_tables()
    await restore_global_chain()  # before any request appends; raises rather than restart at leaf 0
    await ensure_assent_namespace()
    await clear_stored_ip_hashes()
    sweeper = asyncio.create_task(run_sweep_loop()) if billing_settings() else None  # off: nothing runs
    logger.info("[Etch] Server ready — chain initialized (v1/proof + v1/records + v1/assent)")
    yield
    if sweeper:
        sweeper.cancel()


app = FastAPI(
    title="Etch",
    description="System of Record provenance on a tamper-evident hash chain",
    version=__version__,
    lifespan=lifespan,
)

app.include_router(proof_router)
app.include_router(c2pa_router)
app.include_router(records_router)
app.include_router(dooh_router)
app.include_router(assent_router)
app.include_router(assent_docs_router)
app.include_router(glyph_router)
app.include_router(billing_router)
app.include_router(watermark_router)


HEALTH_TIMEOUT_SECONDS = 5


async def _check(name: str, probe) -> bool:
    try:
        await asyncio.wait_for(probe(), HEALTH_TIMEOUT_SECONDS)
        return True
    except Exception as exc:  # noqa: BLE001 — any failure must read as 503, never a 500
        logger.warning(f"[Etch] health check {name} failed: {exc!r}")
        return False


@app.get("/health")
async def health():
    """Ready to serve: the database answers and the document store takes writes. 503 otherwise."""
    probes = {"database": ping, "documents": check_store_async}
    results = await asyncio.gather(*(_check(name, probe) for name, probe in probes.items()))
    checks = {name: "ok" if ok else "fail" for name, ok in zip(probes, results)}
    healthy = all(results)
    body = {"status": "ok" if healthy else "unavailable", "service": "etch", "version": __version__, "checks": checks}
    return JSONResponse(body, status_code=200 if healthy else 503)


if __name__ == "__main__":
    import uvicorn
    uvicorn.run("etch.server:app", host="0.0.0.0", port=8100, reload=True)
