"""PLC approval demo: an agent proposes a setpoint change, a person signs, and only then does the oven move.

    python -m examples.plc_approval.server                        # sign in this browser, nothing leaves the machine
    python -m examples.plc_approval.server --assent https://assent.to   # sign on a phone, by QR code

Run from the repo root. One process holds the simulated PLC (real Modbus TCP), the gateway, a private Etch
server and the Assent signing page. The oven is simulated and the agent is a script, not a model. The
signature, encryption, chain and checks are the real ones.

With --assent the encrypted document and its hashes go to that server, and its chain is permanent.
"""
from __future__ import annotations

import argparse
import asyncio
import copy
import io
import json
import logging
import os
import tempfile
import time
from collections import deque
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import httpx

HERE = Path(__file__).parent
SPA = HERE.parents[1] / "site" / "assent"
HISTORY_S = 180
logger = logging.getLogger("plc_demo")

# (target, reason). The agent works through these in order; each keeps the oven inside its limits.
AGENT_SCRIPT = [
    (378.0, ("Adhesion test failures rose from 0.8% to 3.1% since the heavier glass started at 06:00. "
             "Heavier glass heats more slowly, so the coating is leaving zone 2 under-cured.")),
    (372.0, ("Adhesion failures are back to 0.7%, but gloss is drifting low on the last 400 pieces. "
             "A small step down should hold adhesion and recover gloss.")),
    (365.0, "The heavier glass run is finished. Returning zone 2 to the standard recipe."),
]


def qr_svg(url: str) -> str | None:
    try:
        import qrcode
        import qrcode.image.svg
    except ImportError:
        return None
    out = io.BytesIO()
    qrcode.make(url, image_factory=qrcode.image.svg.SvgPathImage, border=1).save(out)
    return out.getvalue().decode().split("?>", 1)[-1]


def create_app(work_dir: Path, port: int, assent_url: str | None = None):
    """Build the demo app. Sets Etch's storage to ``work_dir`` first, because Etch reads it at import."""
    os.environ["ETCH_DATABASE_URL"] = f"sqlite+aiosqlite:///{work_dir / 'etch.db'}"
    os.environ["ETCH_ASSENT_DOC_DIR"] = str(work_dir / "documents")
    os.environ["ETCH_ASSENT_HOME"] = str(work_dir / "agent")

    from fastapi import FastAPI, HTTPException
    from fastapi.responses import FileResponse, JSONResponse
    from fastapi.staticfiles import StaticFiles

    from etch import assent_docs_api
    from etch.assent_agent import AssentError
    from etch.auth import bootstrap_namespace
    from etch.server import app as etch_app

    from . import plc
    from .gateway import Gateway, Refused
    from .verify import verify

    local = f"http://localhost:{port}"
    history: deque[tuple[float, float, float]] = deque(maxlen=HISTORY_S * 2)
    live: dict[str, Any] = {"step": 0}

    @asynccontextmanager
    async def lifespan(_: FastAPI):
        async with etch_app.router.lifespan_context(etch_app):
            _, api_key = await bootstrap_namespace("Demo plant")
            oven = plc.OvenPLC(365.0)
            await oven.start()
            in_process = httpx.ASGITransport(app=etch_app)
            etch = httpx.AsyncClient(transport=in_process, base_url=local,
                                     headers={"Authorization": f"Bearer {api_key}"})
            assent = (httpx.AsyncClient(timeout=30, headers={"User-Agent": "etch-assent-agent"}) if assent_url
                      else httpx.AsyncClient(transport=in_process, base_url=local))
            base = assent_url or local
            gw = Gateway(oven.port, etch, assent, base, base, work_dir)
            await gw.start()
            live["gateway"] = gw
            tasks = [asyncio.create_task(watch_oven(gw)), asyncio.create_task(watch_approvals(gw))]
            logger.info("PLC listening for Modbus TCP on 127.0.0.1:%d", oven.port)
            yield
            for task in tasks:
                task.cancel()
            await oven.stop()
            await etch.aclose()
            await assent.aclose()

    async def watch_oven(gw: Gateway) -> None:
        while True:
            try:
                setpoint, actual = await gw.watch()
                history.append((time.time(), setpoint, actual))
                live["oven_problem"] = None
            except Exception as exc:  # keep watching, and say so on the page
                logger.exception("oven watch failed")
                live["oven_problem"] = f"Lost the oven: {exc}"
            await asyncio.sleep(0.5)

    async def watch_approvals(gw: Gateway) -> None:
        failing_since: float | None = None
        while True:
            try:
                await gw.poll_invite()
                await gw.poll_approval()
                live["approval_problem"], failing_since = None, None
            except Exception as exc:  # noqa: BLE001  shown on the page, and the next pass retries
                # Normal for a moment: the signature lands before the signed copy finishes uploading.
                logger.info("approval check: %s", exc)
                failing_since = failing_since or time.time()
                if time.time() - failing_since > 10:
                    live["approval_problem"] = str(exc)
            await asyncio.sleep(3 if assent_url else 0.7)

    app = FastAPI(title="PLC approval demo", lifespan=lifespan, docs_url=None, redoc_url=None)

    @app.exception_handler(AssentError)
    @app.exception_handler(Refused)
    async def refused(_, exc: Refused):
        return JSONResponse({"detail": str(exc)}, status_code=409)

    def gateway() -> Gateway:
        return live["gateway"]

    @app.get("/")
    async def page():
        return FileResponse(HERE / "index.html")

    @app.get("/demo/state")
    async def state():
        gw = gateway()
        change = gw.changes[-1] if gw.changes else None
        shown = None
        if change:
            shown = {k: getattr(change, k) for k in
                     ("id", "before", "after", "reason", "state", "progress", "signer", "note")}
            if change.state == "waiting" and change.request:
                shown["sign_url"] = change.request.sign_url
                shown["qr"] = qr_svg(change.request.sign_url) if assent_url else None
        return {
            "history": list(history), "window": HISTORY_S, "change": shown, "root": gw.root,
            "records": [{"index": i, **json.loads(r["signed_json"]), "ts": r["proof"]["timestamp"]}
                        for i, r in enumerate(gw.records)],
            "approver": gw.approver and {"name": gw.approver.name, "email": gw.approver.email},
            "invite": gw.invite and {**{k: gw.invite[k] for k in ("name", "url", "used")},
                                     "qr": qr_svg(gw.invite["url"]) if assent_url else None},
            "problem": live.get("oven_problem") or live.get("approval_problem"),
            "remote": assent_url,
        }

    @app.post("/demo/invite")
    async def invite(name: str, email: str):
        if not assent_url:
            assent_docs_api._upload_limiter.reset()
        await gateway().invite_approver(name, email)
        return {}

    @app.post("/demo/confirm")
    async def confirm(code: str):
        await gateway().confirm_approver(code)
        return {}

    @app.post("/demo/propose")
    async def propose():
        gw = gateway()
        if not assent_url:
            assent_docs_api._upload_limiter.reset()  # the anonymous hourly cap is for the public server
        setpoint, _ = await plc.read_oven(gw.plc_port)
        target, reason = AGENT_SCRIPT[live["step"] % len(AGENT_SCRIPT)]
        if target == setpoint:
            live["step"] += 1
            target, reason = AGENT_SCRIPT[live["step"] % len(AGENT_SCRIPT)]
        await gw.propose(target, reason)
        live["step"] += 1
        return {}

    @app.post("/demo/jump")
    async def jump():
        await gateway().write_without_approval()

    @app.post("/demo/reject")
    async def reject():
        await gateway().reject()
        return {}

    @app.post("/demo/bypass")
    async def bypass():
        """Write straight to the PLC over Modbus, the way anyone on the plant network could."""
        gw = gateway()
        if gw.pending and gw.pending.state == "writing":
            raise HTTPException(409, "the gateway is writing; try again in a second")
        setpoint, _ = await plc.read_oven(gw.plc_port)
        await plc.write_setpoint(gw.plc_port, setpoint + (6 if setpoint < 384 else -6))
        return {}

    @app.get("/demo/evidence.json")
    async def evidence():
        return JSONResponse(gateway().evidence(), headers={
            "Content-Disposition": 'attachment; filename="evidence.json"'})

    @app.post("/demo/verify")
    async def check(tamper: str = ""):
        gw = gateway()
        file, did = copy.deepcopy(gw.evidence()), None
        if tamper == "edit":
            entry = next((r for r in reversed(file["records"])
                          if json.loads(r["signed_json"])["kind"] in ("written", "unapproved_change")), None)
            if entry is None:
                raise HTTPException(409, "there is no setpoint change in the log to edit yet")
            record = json.loads(entry["signed_json"])
            fake = record["before"]
            did = f"Changed {record['after']:g} °F to {fake:g} °F in one record"
            entry["signed_json"] = json.dumps({**record, "after": fake}, sort_keys=True, separators=(",", ":"))
        elif tamper == "delete":
            if len(file["records"]) < 2:
                raise HTTPException(409, "there is nothing after the first record to delete yet")
            gone = json.loads(file["records"].pop()["signed_json"])
            did = f"Deleted the newest record ({gone['kind'].replace('_', ' ')})"
        result = verify(file, gw.root)
        return {"did": did, "ok": result["ok"], "problems": result["problems"], "count": len(result["steps"]),
                "approved": len(result["approved_writes"]), "unapproved": len(result["unapproved_changes"])}

    # The Assent signing page, served the way deploy/Caddyfile.assent serves it.
    app.mount("/assent/assets", StaticFiles(directory=SPA / "assets"))

    @app.get("/enroll/{rest:path}")
    @app.get("/sign/{rest:path}")
    @app.get("/verify/{rest:path}")
    async def assent_page(rest: str):
        return FileResponse(SPA / "index.html")

    app.mount("/", etch_app)
    return app


def main() -> None:
    import uvicorn

    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--port", type=int, default=8200)
    ap.add_argument("--assent", metavar="URL", help="sign on this Assent server instead of locally")
    ap.add_argument("--data", type=Path, help="keep the run here (default: a new temporary folder)")
    args = ap.parse_args()
    work_dir = (args.data or Path(tempfile.mkdtemp(prefix="plc-approval-"))).resolve()
    work_dir.mkdir(parents=True, exist_ok=True)
    if (work_dir / "etch.db").exists():
        ap.error(f"{work_dir} already holds a run; pass an empty folder")
    os.environ.setdefault("ETCH_LOG_LEVEL", "WARNING")
    app = create_app(work_dir, args.port, args.assent.rstrip("/") if args.assent else None)
    print(f"\n  Demo:  http://localhost:{args.port}\n  Data:  {work_dir}\n")
    uvicorn.run(app, host="127.0.0.1", port=args.port, log_level="warning")


if __name__ == "__main__":
    main()
