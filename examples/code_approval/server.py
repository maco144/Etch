"""PLC code approval demo: an agent proposes a program change, a person signs the exact diff, and only then is it released.

    python -m examples.code_approval.server                        # sign in this browser, nothing leaves the machine
    python -m examples.code_approval.server --assent https://assent.to   # sign on a phone, by QR code

Run from the repo root. The repo, its hook and the pushes are real git. The agent is a script, and the demo stops
at the released version: nothing is loaded onto a PLC.
"""
from __future__ import annotations

from pathlib import Path
from typing import Any

from ..approval.server import Demo, run
from .repo import PROGRAM, GitError, Repo

START = """\
PROGRAM JamDetect
(* Stops the case conveyor when a case blocks the photo eye too long. *)
VAR
    PhotoEye    AT %IX0.3 : BOOL;   (* TRUE while a case is in front of it *)
    ResetButton AT %IX0.5 : BOOL;
    ConveyorRun AT %QX0.1 : BOOL;
    BlockedFor  : TON;
    Jammed      : BOOL;
    JAM_TIME    : TIME := T#800ms;
END_VAR

BlockedFor(IN := PhotoEye, PT := JAM_TIME);
IF BlockedFor.Q THEN
    Jammed := TRUE;
ELSIF ResetButton THEN
    Jammed := FALSE;
END_IF;
ConveyorRun := NOT Jammed;
END_PROGRAM
"""

# (what it does, why, edits). The agent offers the next one whose edits still fit the released program.
AGENT_SCRIPT = [
    ("Wait 1.2 s before calling a jam", (
        "The new 24-count cases take about 1.0 s to pass the photo eye, so the 0.8 s limit stops the line on good "
        "cases. 1.2 s lets them through and still catches a real jam."),
     [("T#800ms", "T#1200ms")]),
    ("Count jams", "Maintenance wants to know how often this conveyor jams. This counts each jam once.",
     [("    Jammed      : BOOL;\n", "    Jammed      : BOOL;\n    JamCount    : INT;\n"),
      ("THEN\n    Jammed := TRUE;", "THEN\n    IF NOT Jammed THEN\n        JamCount := JamCount + 1;\n    END_IF;\n    Jammed := TRUE;")]),
    ("Go back to 0.8 s", "The 24-count run is finished. Returning to the standard jam time.",
     [("T#1200ms", "T#800ms")]),
]
# What someone does on the server without asking: the conveyor no longer stops for a jam. The second time, it's undone.
QUICK_FIX = ("ConveyorRun := NOT Jammed;", "ConveyorRun := TRUE;")


class CodeDemo(Demo):
    TITLE = "Signed PLC code changes"
    SCENE = Path(__file__).with_name("scene.html")
    WATCH_S = 1.0

    def __init__(self) -> None:
        self.step = 0
        self.released: dict[str, str] = {}

    async def start(self, work_dir: Path, **connections: Any) -> Any:
        from .gateway import Gateway
        return Gateway(Repo.create(work_dir, START), work_dir=work_dir, **connections)

    async def watch(self, gw: Any) -> None:
        await gw.watch()
        commit = gw.known
        if self.released.get("commit") != commit:
            self.released = {"commit": commit, "program": await gw.target.program(commit)}

    def state(self, gw: Any) -> dict[str, Any]:
        return {"released": self.released, "file": PROGRAM}

    async def propose(self, gw: Any) -> None:
        from .gateway import Refused
        if gw.pending:
            raise Refused("another change is still waiting for a signature")
        program = await gw.target.program(await gw.current())
        for i in range(self.step, self.step + len(AGENT_SCRIPT)):
            title, why, edits = AGENT_SCRIPT[i % len(AGENT_SCRIPT)]
            if all(program.count(old) == 1 for old, _ in edits) and not any(
                    "JamCount" in new and "JamCount" in program for _, new in edits):
                break
        else:
            raise Refused("the agent has nothing to suggest for this version")
        for old, new in edits:
            program = program.replace(old, new)
        commit = await gw.target.agent_branch(program, title)
        await gw.propose(commit, f"{title}. {why}")
        self.step = i + 1

    async def jump(self, gw: Any) -> None:
        change = gw.pending
        try:
            if change:
                await gw.target.agent_push_to_main(change.after)
        except GitError:
            await gw.write_without_approval("the agent pushed to main before a person signed, and git turned it away")
        await gw.write_without_approval()

    async def bypass(self, gw: Any) -> None:
        program = await gw.target.program(await gw.current())
        old, new = QUICK_FIX if QUICK_FIX[0] in program else QUICK_FIX[::-1]
        await gw.target.edit_on_server(program.replace(old, new))

    def tamper(self, file: dict[str, Any]) -> str | None:
        digest, program = next(reversed(file["programs"].items()))
        old, new = QUICK_FIX if QUICK_FIX[0] in program else QUICK_FIX[::-1]
        file["programs"][digest] = program.replace(old, new)
        return f'Changed "{old}" to "{new}"'


if __name__ == "__main__":
    run(CodeDemo())
