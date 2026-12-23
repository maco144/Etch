"""The local server both approval demos run on: the gateway, a private Etch server and the Assent signing page.

The signature, encryption, chain and checks are the real ones. With --assent the encrypted document and its
hashes go to that server, and its chain is permanent.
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
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, ClassVar

import httpx

HERE = Path(__file__).parent
SPA = HERE.parents[1] / "site" / "assent"
logger = logging.getLogger("approval_demo")

class Demo:
    """What one demo adds: its target, its part of the page, and what the buttons do."""

    TITLE: ClassVar[str]
    SCENE: ClassVar[Path]        # its part of page.html
    WATCH_S: ClassVar[float] = 0.5

    async def start(self, work_dir: Path, **connections: Any) -> Any:
        """Open the target and return its Gateway."""
        raise NotImplementedError

    async def stop(self) -> None:
        pass

    async def watch(self, gw: Any) -> None:
        await gw.watch()

    def state(self, gw: Any) -> dict[str, Any]:
        return {}

    async def propose(self, gw: Any) -> None:
        raise NotImplementedError

    async def jump(self, gw: Any) -> None:
        """The agent tries to go ahead before anyone signed."""
        await gw.write_without_approval()

    async def bypass(self, gw: Any) -> None:
        """Someone changes the target without the gateway."""
        raise NotImplementedError

    def tamper(self, file: dict[str, Any]) -> str | None:
        """Edit one thing in an evidence file. Returns what was done, or None if there is nothing to edit."""
        raise NotImplementedError


def qr_svg(url: str) -> str | None:
    try:
        import qrcode
        import qrcode.image.svg
    except ImportError:
        return None
    out = io.BytesIO()
    qrcode.make(url, image_factory=qrcode.image.svg.SvgPathImage, border=1).save(out)
    return out.getvalue().decode().split("?>", 1)[-1]


def create_app(demo: Demo, work_dir: Path, port: int, assent_url: str | None = None):
    """Build the demo app. Sets Etch's storage to ``work_dir`` first, because Etch reads it at import."""
    os.environ["ETCH_DATABASE_URL"] = f"sqlite+aiosqlite:///{work_dir / 'etch.db'}"
    os.environ["ETCH_ASSENT_DOC_DIR"] = str(work_dir / "documents")
    os.environ["ETCH_ASSENT_HOME"] = str(work_dir / "agent")

    from fastapi import FastAPI, HTTPException
    from fastapi.responses import FileResponse, HTMLResponse, JSONResponse
    from fastapi.staticfiles import StaticFiles

    from etch import assent_docs_api
    from etch.assent_agent import AssentError
    from etch.auth import bootstrap_namespace
    from etch.server import app as etch_app

    from ..plc_approval.verify import verify
    from .gateway import Gateway, Refused

    local = f"http://localhost:{port}"
    live: dict[str, Any] = {}

    @asynccontextmanager
    async def lifespan(_: FastAPI):
        async with etch_app.router.lifespan_context(etch_app):
            _, api_key = await bootstrap_namespace("Demo plant")
            in_process = httpx.ASGITransport(app=etch_app)
            etch = httpx.AsyncClient(transport=in_process, base_url=local,
                                     headers={"Authorization": f"Bearer {api_key}"})
            assent = (httpx.AsyncClient(timeout=30, headers={"User-Agent": "etch-assent-agent"}) if assent_url
                      else httpx.AsyncClient(transport=in_process, base_url=local))
            base = assent_url or local
            gw = await demo.start(work_dir, etch=etch, assent=assent, assent_base=base, assent_api=base)
            await gw.start()
            live["gateway"] = gw
            tasks = [asyncio.create_task(watch_target(gw)), asyncio.create_task(watch_approvals(gw))]
            yield
            for task in tasks:
                task.cancel()
            await demo.stop()
            await etch.aclose()
            await assent.aclose()

    async def watch_target(gw: Gateway) -> None:
        while True:
            try:
                await demo.watch(gw)
                live["target_problem"] = None
            except Exception as exc:  # keep watching, and say so on the page
                logger.exception("watch failed")
                live["target_problem"] = f"Lost sight of it: {exc}"
            await asyncio.sleep(demo.WATCH_S)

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

    app = FastAPI(title=demo.TITLE, lifespan=lifespan, docs_url=None, redoc_url=None)

    @app.exception_handler(AssentError)
    @app.exception_handler(Refused)
    async def refused(_, exc: Refused):
        return JSONResponse({"detail": str(exc)}, status_code=409)

    def gateway() -> Gateway:
        return live["gateway"]

    @app.get("/")
    async def page():
        html = (HERE / "page.html").read_text().replace("{{title}}", demo.TITLE)
        return HTMLResponse(html.replace("{{scene}}", demo.SCENE.read_text()))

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
            **demo.state(gw), "change": shown, "root": gw.root,
            "records": [{"index": i, **json.loads(r["signed_json"]), "ts": r["proof"]["timestamp"]}
                        for i, r in enumerate(gw.records)],
            "approver": gw.approver and {"name": gw.approver.name, "email": gw.approver.email},
            "invite": gw.invite and {**{k: gw.invite[k] for k in ("name", "url", "used")},
                                     "qr": qr_svg(gw.invite["url"]) if assent_url else None},
            "problem": live.get("target_problem") or live.get("approval_problem"),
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
        await demo.propose(gw)
        return {}

    @app.post("/demo/jump")
    async def jump():
        await demo.jump(gateway())

    @app.post("/demo/reject")
    async def reject():
        await gateway().reject()
        return {}

    @app.post("/demo/bypass")
    async def bypass():
        gw = gateway()
        if gw.pending and gw.pending.state == "writing":
            raise HTTPException(409, "the gateway is writing; try again in a second")
        await demo.bypass(gw)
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
            did = demo.tamper(file)
            if did is None:
                raise HTTPException(409, "there is nothing in the log to edit yet")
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


def run(demo: Demo) -> None:
    import uvicorn

    ap = argparse.ArgumentParser(description=demo.TITLE)
    ap.add_argument("--port", type=int, default=8200)
    ap.add_argument("--assent", metavar="URL", help="sign on this Assent server instead of locally")
    ap.add_argument("--data", type=Path, help="keep the run here (default: a new temporary folder)")
    args = ap.parse_args()
    work_dir = (args.data or Path(tempfile.mkdtemp(prefix="approval-demo-"))).resolve()
    work_dir.mkdir(parents=True, exist_ok=True)
    if (work_dir / "etch.db").exists():
        ap.error(f"{work_dir} already holds a run; pass an empty folder")
    os.environ.setdefault("ETCH_LOG_LEVEL", "WARNING")
    app = create_app(demo, work_dir, args.port, args.assent.rstrip("/") if args.assent else None)
    print(f"\n  Demo:  http://localhost:{args.port}\n  Data:  {work_dir}\n")
    uvicorn.run(app, host="127.0.0.1", port=args.port, log_level="warning")

