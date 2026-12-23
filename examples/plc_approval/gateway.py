"""The oven behind the approval gateway: a setpoint on a PLC, read and written over Modbus TCP."""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from etch.dooh.keys import KeyPair

from ..approval import gateway as base
from ..approval.gateway import Change, Refused
from . import plc

LIMITS_F = (340.0, 390.0)


@dataclass
class Gateway(base.Gateway):
    """``target`` is the PLC's Modbus port."""

    FORMAT = "etch-plc-evidence/1"
    TAG = "LINE3.OVEN.ZONE2.SETPOINT"
    RECORD_TYPE = "plc"
    TEAM = "The line 3 team"
    ERRORS = (plc.ModbusError,)

    agent_key: KeyPair = field(default_factory=lambda: KeyPair.generate("agent:process-tuner#k1"))
    gateway_key: KeyPair = field(default_factory=lambda: KeyPair.generate("gateway:line3#k1"))

    async def current(self) -> float:
        return (await plc.read_oven(self.target))[0]

    async def baseline(self) -> dict[str, Any]:
        return {"setpoint": self.known, "unit": "F", "limits": list(LIMITS_F)}

    async def describe(self, before: float, after: float) -> dict[str, Any]:
        return {"before": before, "after": after, "unit": "F"}

    async def check(self, change: Change) -> None:
        if not LIMITS_F[0] <= change.after <= LIMITS_F[1]:
            raise Refused(f"{change.after:g} F is outside the {LIMITS_F[0]:g} to {LIMITS_F[1]:g} F limits")

    async def document(self, change: Change) -> tuple[str, str, None]:
        return "Approve a machine setpoint change", "\n".join([
            "Line 3 curing oven, zone 2",
            "",
            f"Change the setpoint from {change.before:g} F to {change.after:g} F.",
            "",
            f"Why: {change.reason}",
            "",
            f"Allowed range: {LIMITS_F[0]:g} F to {LIMITS_F[1]:g} F",
            f"PLC tag: {self.TAG}",
            f"Change: {change.id}",
            "",
            "SHA-256 of the proposal this signature covers:",
            change.proposal_sha256,
            "",
            (f"Signing lets the gateway write {change.after:g} F to the PLC. If nobody signs within "
             f"{base.APPROVAL_WINDOW_S // 60} minutes, nothing is written."),
        ]), None

    async def apply(self, change: Change) -> None:
        await plc.write_setpoint(self.target, change.after)

    def show(self, value: float) -> str:
        return f"{value:g} F"

    async def watch(self) -> tuple[float, float]:
        """Also returns the oven's setpoint and actual temperature, for the chart."""
        async with self._lock:
            setpoint, actual = await plc.read_oven(self.target)
            await self._note_drift(setpoint)
        return setpoint, actual
