#!/usr/bin/env python3
"""Check an evidence file from the PLC setpoint or PLC code demo offline. No server, no Etch code: the standard library plus `cryptography`.

    python verify.py evidence.json --root <chain root you were given separately>
    python verify.py evidence.json --root <root> --program JamDetect.st     # who approved this exact file?

Without --root this proves the file agrees with itself. Someone who controls the gateway could rebuild
the whole file and still pass that. A root you saved earlier is what catches them.
"""
from __future__ import annotations

import argparse
import base64
import difflib
import hashlib
import json
import sys
from datetime import datetime
from pathlib import Path
from typing import Any

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric import ec, padding
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
from cryptography.hazmat.primitives.hashes import SHA256
from cryptography.hazmat.primitives.serialization import load_der_public_key

GENESIS = "0" * 64
CLOCK_TOLERANCE_S = 120  # Assent and the gateway may run on different machines


def sha256(data: bytes | str) -> str:
    return hashlib.sha256(data.encode() if isinstance(data, str) else data).hexdigest()


def proof_problems(proof: dict[str, Any], record_hash: str) -> list[str]:
    """Recompute one Etch inclusion proof from its published formula."""
    problems = []
    if sha256(proof["payload_json"]) != proof["payload_hash"]:
        problems.append("the chain entry's payload was altered")
    if json.loads(proof["payload_json"]).get("record_hash") != record_hash:
        problems.append("the content does not match the hash on the chain")
    leaf = sha256(f"{proof['prev_root']}:record_commit:{proof['payload_hash']}:{proof['timestamp']}")
    if leaf != proof["leaf_hash"]:
        problems.append("the chain entry does not recompute")
    if sha256(f"{proof['prev_root']}:{proof['leaf_hash']}") != proof["mmr_root"]:
        problems.append("the chain root does not recompute")
    return problems


def signature_ok(public_b64url: str, message: str, signature_b64: str) -> bool:
    try:
        raw = base64.urlsafe_b64decode(public_b64url + "=" * (-len(public_b64url) % 4))
        Ed25519PublicKey.from_public_bytes(raw).verify(base64.b64decode(signature_b64), message.encode())
        return True
    except (InvalidSignature, ValueError):
        return False


def _statements(approver: dict, email_hash: str | None, document_id: str, document_sha256: str) -> list[dict]:
    """What the approver's device may have signed. Since /2 the statement names Etch's salted hash of the email,
    which nobody without Etch's salt can recompute, so it must be the hash on the Assent event (``email_hash``, as
    the gateway's signed ``approved`` record keeps it), like etch/passkey.py; the registered key says who signed."""
    common = {"document_id": document_id, "document_hash": document_sha256, "name": approver["name"]}
    return [{"type": "etch-assent-passkey/1", **common, "email": approver["email"]},
            *([{"type": "etch-assent-passkey/2", **common, "email_hash": email_hash}] if email_hash else [])]


def passkey_ok(passkey: dict[str, str] | None, approver: dict, email_hash: str | None, document_id: str,
               document_sha256: str) -> bool:
    """Did the registered approver's own device sign this document, after a fingerprint, face or PIN check?

    The gateway never holds that device's key, so not even whoever runs the gateway can make this up.
    """
    try:
        client_data, authenticator = (base64.b64decode(passkey[k]) for k in ("client_data_json", "authenticator_data"))
        client = json.loads(client_data)
        challenge = base64.urlsafe_b64encode(hashlib.sha256(passkey["statement"].encode()).digest()).rstrip(b"=")
        if (json.loads(passkey["statement"]) not in _statements(approver, email_hash, document_id, document_sha256)
                or client["type"] != "webauthn.get" or client["challenge"] != challenge.decode()
                or authenticator[32] & 0x05 != 0x05):  # present, and checked by the device
            return False
        key = load_der_public_key(base64.b64decode(approver["public_key"]))
        how = ([ec.ECDSA(SHA256())] if isinstance(key, ec.EllipticCurvePublicKey) else [padding.PKCS1v15(), SHA256()])
        key.verify(base64.b64decode(passkey["signature"]), authenticator + hashlib.sha256(client_data).digest(), *how)
        return True
    except (InvalidSignature, AttributeError, IndexError, KeyError, TypeError, ValueError):
        return False


def program_diff(before: str, after: str) -> str:
    """The changed lines, as the approver saw them."""
    return "\n".join(difflib.unified_diff(before.split("\n"), after.split("\n"), "before", "after", lineterm=""))


def program_problems(record: dict[str, Any], programs: dict[str, str]) -> list[str]:
    """For code: are the full programs in the file, and is the recorded diff really the difference?"""
    wanted = [record[k] for k in ("sha256", "before_sha256", "after_sha256") if k in record]
    texts = [programs.get(digest) for digest in wanted]
    if None in texts:
        return ["the program text is missing from the file"]
    if any(sha256(text) != digest for text, digest in zip(texts, wanted, strict=True)):
        return ["the program text was altered"]
    if "diff" in record and record["diff"] != program_diff(*texts):
        return ["the lines shown for approval are not the lines that changed"]
    return []


def approver_for(change_id: str, history: list[dict]) -> dict | None:
    """The approver whose passkey was required when this change was sent out."""
    sent = next((i for i, r in enumerate(history)
                 if r["kind"] == "approval_requested" and r["change_id"] == change_id), 0)
    return next((r for r in reversed(history[:sent]) if r["kind"] == "approver_registered"), None)


def check_write(written: dict, history: list[dict], times: dict[str, float], approvals: dict) -> list[str]:
    """Everything that must be true before a write counts as approved by a person."""
    cid = written["change_id"]
    mine = {r["kind"]: r for r in history if r.get("change_id") == cid and r["kind"] != "refused"}
    proposal, requested, approved = (mine.get(k) for k in ("proposal", "approval_requested", "approved"))
    if not (proposal and requested and approved):
        return ["it was written without a complete approval before it"]
    files = approvals.get(cid)
    if not files:
        return ["the signed document is missing from the file"]
    sent, signed = base64.b64decode(files["sent_pdf"]), base64.b64decode(files["signed_pdf"])
    problems = []
    if not proposal["_hash"] == requested["proposal_sha256"] == approved["proposal_sha256"]:
        problems.append("the approval is for a different proposal")
    if proposal["_hash"].encode() not in sent:
        problems.append("the document sent for signature does not name this proposal")
    if sha256(sent) != requested["document_sha256"]:
        problems.append("the document sent for signature was altered")
    if sha256(signed) != approved["signed_pdf_sha256"]:
        problems.append("the signed document was altered")
    if not proposal["after"] == approved["will_write"] == written["after"] or proposal["before"] != written["before"]:
        problems.append("the value written is not the value that was approved")
    if proposal.get("after_sha256") != written.get("after_sha256"):
        problems.append("the program released is not the program that was approved")
    # The approver on record when this was sent out. Once there is one, nobody else's signature will do.
    approver = approver_for(cid, history)
    if approver and not passkey_ok(files.get("approver_passkey"), approver, (approved.get("signer") or {}).get(
            "email_hash"), requested["document_id"], requested["document_sha256"]):
        problems.append(f"it was not signed with {approver['name']}'s registered passkey")
    proof = files["assent_proof"]
    problems += [f"Assent proof: {p}" for p in proof_problems(proof, sha256(signed))]
    if json.loads(proof["payload_json"]).get("external_id") != requested["document_id"]:
        problems.append("the Assent proof is for a different document")
    if not (times[proposal["_hash"]] - CLOCK_TOLERANCE_S <= proof["timestamp"]
            <= times[approved["_hash"]] + CLOCK_TOLERANCE_S):
        problems.append("the signature was not made between the proposal and the write")
    return problems


def verify(evidence: dict[str, Any], root: str | None = None) -> dict[str, Any]:
    """Return {ok, problems, steps, approved_writes, unapproved_changes, root_checked, after_root}.

    For code, also ``releases``: every version that was live, oldest first, and who approved it.
    """
    problems: list[str] = []
    steps: list[dict[str, Any]] = []
    history: list[dict[str, Any]] = []
    times: dict[str, float] = {}
    keys: dict[str, dict[str, str]] = {}
    prev_root, root_at = GENESIS, None
    code = evidence.get("format") == "etch-code-evidence/1"
    live: float | str | None = None  # the setpoint, or the released commit
    releases: list[dict[str, Any]] = []
    approved_writes, unapproved = [], []

    for i, entry in enumerate(evidence["records"]):
        proof, digest = entry["proof"], sha256(entry["signed_json"])
        record = json.loads(entry["signed_json"])
        kind = record["kind"]
        found = proof_problems(proof, digest)
        if proof["prev_root"] != prev_root or proof["leaf_index"] != i:
            found.append("it does not follow the record before it")
        prev_root = proof["mmr_root"]
        if root and prev_root == root:
            root_at = i

        if i == 0:
            keys = record.get("keys", {})
            if kind != "baseline":
                found.append("the file does not start at the baseline record")
        elif kind == "baseline":
            found.append("the log starts over here, which could hide a change")
        key = keys.get("agent" if kind == "proposal" else "gateway", {})
        if record["key_id"] != key.get("id") or not signature_ok(
                key.get("public", ""), entry["signed_json"], entry["signature"]):
            found.append("the signature on it is not valid")

        if kind == "baseline":
            live = record["commit" if code else "setpoint"]
        elif kind in ("written", "unapproved_change"):
            if record["before"] != live:
                found.append(f"a {'release' if code else 'setpoint change'} is missing before it")
            live = record["after"]
            if kind == "written":
                wrong = check_write(record, history, times, evidence["approvals"])
                found += wrong
                if not wrong:
                    approved_writes.append(record)
            else:
                unapproved.append(record)
        if code and kind in ("baseline", "proposal", "written", "unapproved_change"):
            found += program_problems(record, evidence["programs"])
            if kind != "proposal":
                approver = approver_for(record["change_id"], history) if kind == "written" else None
                typed = next((r["signer"] for r in reversed(history) if r["kind"] == "approved"
                              and r["change_id"] == record.get("change_id")), None) or {}
                releases.append({"commit": live, "sha256": record.get("after_sha256") or record["sha256"],
                                 "at": record["at"], "how": kind,
                                 "by": f"{approver['name']}'s registered passkey" if approver else
                                 f"someone who gave the name {typed.get('name') or typed.get('email') or 'nobody'}"})
        times[digest] = proof["timestamp"]
        history.append({**record, "_hash": digest})
        steps.append({"index": i, "kind": kind, "problems": found})
        problems += [f"record {i} ({kind}): {p}" for p in found]

    if not steps:
        problems.append("the file has no records")
    if root and root_at is None:
        problems.append("the chain never reaches the root you were given: history was rewritten or cut short")
    return {
        "ok": not problems, "problems": problems, "steps": steps,
        "approved_writes": approved_writes, "unapproved_changes": unapproved, "releases": releases,
        "root_checked": bool(root), "after_root": len(steps) - 1 - root_at if root_at is not None else None,
    }


def shown(value: float | str) -> str:
    return value[:10] if isinstance(value, str) else f"{value:g}"


def when(record: dict[str, Any]) -> str:
    return datetime.fromisoformat(record["at"]).strftime("%Y-%m-%d %H:%M:%S UTC")


def who_approved(releases: list[dict[str, Any]], program: bytes) -> tuple[bool, str]:
    """Was this exact file ever live, and did a person approve it? Newest match wins."""
    at = next((i for i in reversed(range(len(releases))) if releases[i]["sha256"] == sha256(program)), None)
    if at is None:
        return False, "this file was never a released version"
    release = releases[at]
    state = "the current version" if at == len(releases) - 1 else "an older version, since replaced"
    if release["how"] == "baseline":
        return True, f"{state}. It was already live when the log started, so the log has no approval for it"
    if release["how"] == "unapproved_change":
        return False, f"{state}. NOBODY APPROVED IT. Seen {when(release)}"
    return True, f"{state}. Approved by {release['by']}, released {when(release)}"


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("evidence", type=Path)
    ap.add_argument("--root", help="chain root you received separately from this file")
    ap.add_argument("--program", type=Path, help="a PLC program file: say who approved this exact version")
    args = ap.parse_args()
    try:
        result = verify(json.loads(args.evidence.read_text()), args.root)
    except (KeyError, TypeError, ValueError, AttributeError) as exc:
        print(f"FAILED: not a readable evidence file ({type(exc).__name__}: {exc})")
        return 1

    for label, seen, rows in (("approved  ", "", result["approved_writes"]),
                              ("UNAPPROVED", "seen ", result["unapproved_changes"])):
        for w in rows:
            unit = f" {w['unit']}" if "unit" in w else ""
            print(f"{label}  {shown(w['before'])} -> {shown(w['after'])}{unit}  {w['tag']}  {seen}{when(w)}")
    for p in result["problems"]:
        print(f"problem     {p}")
    n = len(result["steps"])
    if not result["ok"]:
        print(f"\nFAILED: this evidence was altered or is incomplete ({n} records)")
        return 1
    print(f"\nOK: {n} records, unaltered and in order")
    if not result["root_checked"]:
        print("No --root given, so this only shows the file agrees with itself.")
    elif result["after_root"]:
        print(f"{result['after_root']} record(s) came after your root and are not covered by it.")
    if args.program:
        approved, answer = who_approved(result["releases"], args.program.read_bytes())
        print(f"\n{args.program.name}: {answer}")
        return 0 if approved else 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
