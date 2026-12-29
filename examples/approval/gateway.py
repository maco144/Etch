"""The gateway between an AI agent and something it may not change alone. It applies a change only when a person signed.

    agent ──propose──► gateway ──PDF──► Etch Assent ──► a person signs
                          │                                   │
                          │◄──────── signed PDF + proof ──────┘
                          ├── commit "approved" to Etch       (before the write: no evidence, no write)
                          ├── apply the change, read it back
                          └── commit "written" to Etch

Once an approver is registered, only their passkey approves: a signature under any name by anyone else
who has the link comes back as a refusal.

Every record is signed (ed25519), hashed, and committed to one Etch namespace. The full text stays here;
Etch gets the hash. The first record carries both public keys, so whoever holds a later chain root
has pinned the keys too. ``plc_approval/verify.py`` checks the exported evidence without this code or a server.

Subclasses say what is being changed: ``plc_approval`` an oven setpoint, ``code_approval`` a PLC program in git.
"""
from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import secrets
import time
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, ClassVar

import httpx

from etch import assent_agent, enroll
from etch.approvers import Approver
from etch.assent_agent import AssentError, NotApproved
from etch.dooh.keys import KeyPair

APPROVAL_WINDOW_S = 15 * 60


class Refused(Exception):
    """The gateway will not do this. The reason is on the chain when an agent caused it."""


@dataclass
class Change:
    id: str
    before: Any
    after: Any
    reason: str
    proposal_sha256: str
    sent_pdf: bytes
    created_at: float
    state: str = "waiting"  # waiting | writing | written | rejected | expired | refused
    request: assent_agent.SignatureRequest | None = None
    progress: str = "sent"
    signer: dict[str, Any] | None = None
    note: str | None = None
    signed_pdf: bytes | None = None
    assent_proof: dict[str, Any] | None = None
    approver_passkey: dict[str, Any] | None = None  # what the registered approver's device signed
    approver_email_hash: str | None = None  # the email_hash on the approver's Assent event, which a /2 passkey names


@dataclass
class Gateway:
    target: Any                # what the subclass reads and writes
    etch: httpx.AsyncClient    # the plant's Etch, authenticated
    assent: httpx.AsyncClient  # wherever the approver signs
    assent_base: str           # host in the sign link
    assent_api: str
    work_dir: Path
    agent_key: KeyPair = field(default_factory=lambda: KeyPair.generate("agent#k1"))
    gateway_key: KeyPair = field(default_factory=lambda: KeyPair.generate("gateway#k1"))
    records: list[dict[str, Any]] = field(default_factory=list)
    changes: list[Change] = field(default_factory=list)
    known: Any = None  # the last value we put there or recorded
    approver: Approver | None = None
    invite: dict[str, Any] | None = None  # {enrollment_id, url, name, email, used}
    _lock: asyncio.Lock = field(default_factory=asyncio.Lock)  # one PLC decision at a time

    # --- what a subclass fills in ------------------------------------------

    FORMAT: ClassVar[str]              # evidence format
    TAG: ClassVar[str]                 # what is being changed, on every record
    RECORD_TYPE: ClassVar[str]         # prefix for the Etch record type
    TEAM: ClassVar[str]                # who an approver is invited by
    ERRORS: ClassVar[tuple] = ()       # what a failed read or write raises

    async def current(self) -> Any:
        raise NotImplementedError

    async def baseline(self) -> dict[str, Any]:
        """What the first record says about the starting point."""
        raise NotImplementedError

    async def describe(self, before: Any, after: Any) -> dict[str, Any]:
        """What a record says about a move from ``before`` to ``after``. Must hold those two keys."""
        raise NotImplementedError

    async def check(self, change: Change) -> None:
        """Raise Refused if no person should even be asked."""

    async def document(self, change: Change) -> tuple[str, str, str | None]:
        """Title, text and optional diff of what the person signs. The text must hold the proposal's hash."""
        raise NotImplementedError

    async def apply(self, change: Change) -> None:
        raise NotImplementedError

    def show(self, value: Any) -> str:
        return str(value)

    # --- evidence --------------------------------------------------------

    async def _commit(self, kind: str, body: dict[str, Any], key: KeyPair | None = None) -> str:
        """Sign a record and commit its hash to Etch. Returns the hash. Raises if it isn't provably stored."""
        key = key or self.gateway_key
        signed_json = json.dumps(
            {"kind": kind, "at": datetime.now(UTC).isoformat(), "tag": self.TAG, "key_id": key.key_id, **body},
            sort_keys=True, separators=(",", ":"))
        digest = hashlib.sha256(signed_json.encode()).hexdigest()
        res = await self.etch.post("/v1/records", json={
            "record_hash": digest, "record": {"type": f"{self.RECORD_TYPE}.{kind}", "id": body.get("change_id", self.TAG)}})
        res.raise_for_status()
        record_id = res.json()["id"]
        # The receipt alone doesn't prove the row was stored; a proof can only be built from the stored row.
        proof = await self.etch.get(f"/v1/records/{record_id}/proof")
        proof.raise_for_status()
        self.records.append({
            "record_id": record_id,
            "signed_json": signed_json,
            "signature": base64.b64encode(key.sign(signed_json.encode())).decode(),
            "proof": proof.json(),
        })
        return digest

    @property
    def root(self) -> str:
        return self.records[-1]["proof"]["mmr_root"]

    def evidence(self) -> dict[str, Any]:
        def b64(data: bytes) -> str:
            return base64.b64encode(data).decode()

        return {
            "format": self.FORMAT,
            "records": [dict(r) for r in self.records],
            "approvals": {
                c.id: {"document_id": c.request.document_id, "sent_pdf": b64(c.sent_pdf),
                       "signed_pdf": b64(c.signed_pdf), "assent_proof": c.assent_proof,
                       "approver_passkey": c.approver_passkey}
                for c in self.changes if c.request and c.signed_pdf
            },
        }

    async def start(self) -> None:
        self.known = await self.current()
        await self._commit("baseline", {
            **await self.baseline(),
            "keys": {"agent": {"id": self.agent_key.key_id, "public": self.agent_key.public_b64},
                     "gateway": {"id": self.gateway_key.key_id, "public": self.gateway_key.public_b64}}})

    # --- who may approve ---------------------------------------------------

    async def invite_approver(self, name: str, email: str) -> None:
        async with self._lock:
            if self.pending:
                raise Refused("a change is waiting for a signature; settle it first")
            made = await enroll.invite_approver(name, email, self.TEAM, base_url=self.assent_base,
                                                api_url=self.assent_api, client=self.assent)
            self.invite = {**made, "name": name.strip(), "email": email.strip(), "used": False}

    async def poll_invite(self) -> None:
        invite = self.invite
        if invite and not invite["used"]:
            invite["used"] = await enroll.has_registered(
                invite["enrollment_id"], api_url=self.assent_api, client=self.assent)

    async def confirm_approver(self, code: str) -> None:
        """From here on, only this person's passkey can approve a change."""
        async with self._lock:
            if self.pending or not self.invite:
                raise Refused("there is no invite to confirm right now")
            approver = await enroll.confirm_approver(
                self.invite["enrollment_id"], code, api_url=self.assent_api, client=self.assent)
            self.approver, self.invite = approver, None
            await self._commit("approver_registered", {
                k: getattr(approver, k) for k in ("name", "email", "public_key", "key_sha256", "enrollment_id")})

    # --- what the agent may ask for ---------------------------------------

    @property
    def pending(self) -> Change | None:
        return next((c for c in self.changes if c.state in ("waiting", "writing")), None)

    async def propose(self, after: Any, reason: str) -> Change:
        """Record the agent's proposal and send it to a person. Nothing is applied here."""
        async with self._lock:
            if self.pending:
                raise Refused("another change is still waiting for a signature")
            before = await self.current()
            await self._note_drift(before)
            change_id = f"chg_{secrets.token_hex(4)}"
            digest = await self._commit("proposal", {
                "change_id": change_id, **await self.describe(before, after), "reason": reason,
            }, self.agent_key)
            change = Change(change_id, before, after, reason, digest, b"", time.time())
            self.changes.append(change)
            try:
                await self.check(change)
                await self._send_for_signature(change)
            except (Refused, AssentError, httpx.HTTPError) as exc:
                change.state, change.note = "refused", str(exc)
                await self._commit("refused", {"change_id": change_id, "why": str(exc)})
                raise Refused(str(exc)) from exc
            return change

    async def _send_for_signature(self, change: Change) -> None:
        title, text, diff = await self.document(change)
        change.sent_pdf = assent_agent.text_to_pdf(title, text, requested_by=self.agent_key.key_id, diff=diff)
        change.request = await assent_agent.request_signature(
            pdf=change.sent_pdf, title=title, base_url=self.assent_base, api_url=self.assent_api, client=self.assent,
            approver=self.approver.email if self.approver else None)
        await self._commit("approval_requested", {
            "change_id": change.id, "proposal_sha256": change.proposal_sha256,
            "document_id": change.request.document_id, "document_sha256": change.request.document_hash,
            "approver_key_sha256": change.request.approver_key_sha256})

    async def write_without_approval(self, why: str = "agent asked to write before a person signed") -> None:
        """What happens when the agent asks to write before anyone has signed."""
        async with self._lock:
            change = self.pending
            if not change or change.state != "waiting":
                raise Refused("there is no change waiting for a signature")
            await self._commit("refused", {"change_id": change.id, "why": why})
        raise Refused("nobody has signed for this change, so nothing changed")

    async def reject(self) -> None:
        async with self._lock:
            change = self.pending
            if not change or change.state != "waiting":
                raise Refused("there is no change waiting for a signature")
            change.state = "rejected"
            await self._commit("rejected", {"change_id": change.id})

    # --- the only path to a write -----------------------------------------

    async def poll_approval(self) -> None:
        """Move the waiting change forward if its document has been signed or has expired."""
        change = self.pending
        if not change or change.state != "waiting" or not change.request:
            return
        if time.time() - change.created_at > APPROVAL_WINDOW_S:
            async with self._lock:
                if change.state == "waiting":
                    change.state = "expired"
                    await self._commit("expired", {"change_id": change.id})
            return
        document_id = change.request.document_id
        status = await assent_agent.signature_status(document_id, api_url=self.assent_api, client=self.assent)
        change.progress = status["state"]
        if status["state"] != "finalized":
            return
        # Raises until the signer's browser has returned the encrypted copy; the next poll tries again.
        try:
            signed = await assent_agent.fetch_signed(
                document_id, output_path=self.work_dir / f"{change.id}-signed.pdf",
                api_url=self.assent_api, client=self.assent)
        except NotApproved as exc:
            async with self._lock:
                if change.state == "waiting":
                    change.state, change.note = "refused", str(exc)
                    await self._commit("refused", {"change_id": change.id, "why": str(exc)})
            return
        proof = await self._assent_proof(signed["proof"]["record_id"])
        if signed["approved_by"]:
            event = json.loads((await self._assent_proof(signed["approved_by"]["record_id"]))["event_json"])
            change.approver_passkey = event["signer"]["passkey"]
            change.approver_email_hash = event["signer"].get("email_hash")
        async with self._lock:
            if change.state == "waiting":  # not rejected while we were downloading
                change.signed_pdf = Path(signed["path"]).read_bytes()
                change.assent_proof = proof
                await self._approve_and_write(change, signed)

    async def _assent_proof(self, record_id: str) -> dict[str, Any]:
        res = await self.assent.get(f"{self.assent_api}/v1/assent/records/{record_id}/proof")
        res.raise_for_status()
        return res.json()

    async def _approve_and_write(self, change: Change, signed: dict[str, Any]) -> None:
        change.state = "writing"
        try:
            if not signed["signatures"]:
                raise Refused("the document came back without a signature on it")
            if not (signed["chain_intact"] and signed["proof"]["verified"] and signed["opened_copy_matches_sent"]):
                raise Refused("the signed document did not check out against the Assent chain")
            current = await self.current()
            await self._note_drift(current)
            if current != change.before:
                raise Refused(f"it moved to {self.show(current)} after this was proposed; propose it again")
            by = signed["approved_by"]
            change.signer = {k: by[k] for k in ("name", "email")} if by else signed["signatures"][-1]["signer"]
            if by and change.approver_email_hash:  # so the offline verifiers can hold a /2 passkey statement to it
                change.signer["email_hash"] = change.approver_email_hash
            await self._commit("approved", {
                "change_id": change.id, "proposal_sha256": change.proposal_sha256, "will_write": change.after,
                "signed_pdf_sha256": signed["sha256"], "assent_record_id": signed["proof"]["record_id"],
                "signer": change.signer, "approver_key_sha256": by and by["key_sha256"],
                "signer_identity": "Signed with this approver's registered passkey." if by
                else assent_agent.SIGNER_IDENTITY_NOTE})
            # Tell the monitor what to expect first: a failed write may still have landed.
            self.known = change.after
            await self.apply(change)
            readback = await self.current()
            self.known = readback
            await self._commit("written", {"change_id": change.id, **await self.describe(current, readback)})
            if readback != change.after:
                raise Refused(f"wrote {self.show(change.after)} but it reads back {self.show(readback)}")
            change.state = "written"
        except (Refused, httpx.HTTPError, *self.ERRORS) as exc:
            change.state, change.note = "refused", str(exc)
            await self._commit("refused", {"change_id": change.id, "why": str(exc)})

    # --- changes nobody asked us about -------------------------------------

    async def _note_drift(self, observed: Any) -> None:
        if observed != self.known:
            before, self.known = self.known, observed
            await self._commit("unapproved_change", await self.describe(before, observed))

    async def watch(self) -> None:
        """Look at the target, and put any change that skipped the gateway on the chain."""
        async with self._lock:
            await self._note_drift(await self.current())
