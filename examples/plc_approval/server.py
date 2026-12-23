"""PLC approval demo: an agent proposes a setpoint change, a person signs, and only then does the oven move.

    python -m examples.plc_approval.server                        # sign in this browser, nothing leaves the machine
    python -m examples.plc_approval.server --assent https://assent.to   # sign on a phone, by QR code

Run from the repo root. The PLC speaks real Modbus TCP; the oven behind it is simulated and the agent is a script.
"""
from __future__ import annotations

import json
import time
from collections import deque
from pathlib import Path
from typing import Any

from ..approval.server import Demo, run
from . import plc

HISTORY_S = 180

# (target, reason). The agent works through these in order; each keeps the oven inside its limits.
AGENT_SCRIPT = [
    (378.0, ("Adhesion test failures rose from 0.8% to 3.1% since the heavier glass started at 06:00. "
             "Heavier glass heats more slowly, so the coating is leaving zone 2 under-cured.")),
    (372.0, ("Adhesion failures are back to 0.7%, but gloss is drifting low on the last 400 pieces. "
             "A small step down should hold adhesion and recover gloss.")),
    (365.0, "The heavier glass run is finished. Returning zone 2 to the standard recipe."),
]


class OvenDemo(Demo):
    TITLE = "Signed setpoint changes"
    SCENE = Path(__file__).with_name("scene.html")

    def __init__(self) -> None:
        self.history: deque[tuple[float, float, float]] = deque(maxlen=HISTORY_S * 2)
        self.step = 0

    async def start(self, work_dir: Path, **connections: Any) -> Any:
        from .gateway import Gateway
        self.oven = plc.OvenPLC(365.0)
        await self.oven.start()
        return Gateway(self.oven.port, work_dir=work_dir, **connections)

    async def stop(self) -> None:
        await self.oven.stop()

    async def watch(self, gw: Any) -> None:
        self.history.append((time.time(), *await gw.watch()))

    def state(self, gw: Any) -> dict[str, Any]:
        return {"history": list(self.history), "window": HISTORY_S}

    async def propose(self, gw: Any) -> None:
        setpoint = await gw.current()
        if AGENT_SCRIPT[self.step % len(AGENT_SCRIPT)][0] == setpoint:
            self.step += 1
        await gw.propose(*AGENT_SCRIPT[self.step % len(AGENT_SCRIPT)])
        self.step += 1

    async def bypass(self, gw: Any) -> None:
        """Write straight to the PLC over Modbus, the way anyone on the plant network could."""
        setpoint = await gw.current()
        await plc.write_setpoint(gw.target, setpoint + (6 if setpoint < 384 else -6))

    def tamper(self, file: dict[str, Any]) -> str | None:
        entry = next((r for r in reversed(file["records"])
                      if json.loads(r["signed_json"])["kind"] in ("written", "unapproved_change")), None)
        if entry is None:
            return None
        record = json.loads(entry["signed_json"])
        entry["signed_json"] = json.dumps({**record, "after": record["before"]}, sort_keys=True, separators=(",", ":"))
        return f"Changed {record['after']:g} °F to {record['before']:g} °F in one record"


if __name__ == "__main__":
    run(OvenDemo())
