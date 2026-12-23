"""A PLC program behind the approval gateway. ``main`` in the plant's repo moves only to a commit a person signed for."""
from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass, field
from typing import Any

from etch.dooh.keys import KeyPair

from ..approval import gateway as base
from ..approval.gateway import Change, Refused
from ..plc_approval.verify import program_diff
from .repo import PROGRAM, GitError


@dataclass
class Gateway(base.Gateway):
    """``target`` is the plant's Repo. Values are commit ids."""

    FORMAT = "etch-code-evidence/1"
    TAG = PROGRAM
    RECORD_TYPE = "code"
    TEAM = "The controls team"
    ERRORS = (GitError,)

    agent_key: KeyPair = field(default_factory=lambda: KeyPair.generate("agent:plc-coder#k1"))
    gateway_key: KeyPair = field(default_factory=lambda: KeyPair.generate("gateway:plant-repo#k1"))
    programs: dict[str, str] = field(default_factory=dict)  # sha256 -> text, for the evidence file

    async def _keep(self, commit: str) -> tuple[str, str]:
        text = await self.target.program(commit)
        digest = hashlib.sha256(text.encode()).hexdigest()
        self.programs[digest] = text
        return text, digest

    def evidence(self) -> dict[str, Any]:
        return {**super().evidence(), "programs": dict(self.programs)}

    async def current(self) -> str:
        return await self.target.head()

    async def baseline(self) -> dict[str, Any]:
        return {"commit": self.known, "sha256": (await self._keep(self.known))[1]}

    async def describe(self, before: str, after: str) -> dict[str, Any]:
        (old, old_sha), (new, new_sha) = await self._keep(before), await self._keep(after)
        return {"before": before, "after": after, "before_sha256": old_sha, "after_sha256": new_sha,
                "diff": program_diff(old, new)}

    async def check(self, change: Change) -> None:
        """The person signs what the document shows, so refuse anything it could not show them."""
        if await self.target.parents(change.after) != [change.before]:
            raise Refused("the commit is not one step on top of the released version")
        touched = await self.target.changed(change.before, change.after)
        if not re.fullmatch(rf":100644 100644 [0-9a-f]+ [0-9a-f]+ M\t{re.escape(PROGRAM)}", touched):
            raise Refused(f"the commit changes something other than the text of {PROGRAM}")
        if re.search(r"[^\n\x20-\x7e]", await self.target.program(change.after)):
            raise Refused("the program contains characters that would not show in the document")

    async def document(self, change: Change) -> tuple[str, str, str]:
        moved = await self.describe(change.before, change.after)
        return "Approve a PLC program change", "\n".join([
            f"Release a new version of {PROGRAM}.",
            "",
            f"Why: {change.reason}",
            "",
            f"Commit: {change.after}",
            f"Replaces: {change.before}",
            f"Change: {change.id}",
            "",
            "SHA-256 of the proposal this signature covers:",
            change.proposal_sha256,
            "",
            (f"Signing lets the gateway release this exact version. If nobody signs within "
             f"{base.APPROVAL_WINDOW_S // 60} minutes, nothing is released."),
            "",
            "Every line that changes:",
        ]), moved["diff"].split("\n", 2)[-1]  # without the before/after header lines

    async def apply(self, change: Change) -> None:
        try:
            await self.target.release(change.before, change.after)
        except GitError:
            self.known = change.before  # git moves a branch completely or not at all
            raise

    def show(self, value: str) -> str:
        return value[:10]
