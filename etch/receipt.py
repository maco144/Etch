"""A portable approval receipt: one file that shows a registered approver's passkey signed a document.

    etch-assent-receipt export <document_id> [-o receipt.json]   # needs the network, once
    etch-assent-receipt verify receipt.json [--key <sha256>] [--root <saved root>]  # works with networking off

The file holds the signed PDF, every Assent event for the document with its inclusion proof, and the approver's
public key from the local registry. ``verify`` checks, offline:

- the signed PDF's SHA-256 is the ``finalized`` hash in the events;
- each event recomputes to its entry on Etch's chain, signer included, and the events follow one another;
- a ``signed`` event carries a passkey signature, by the approver's public key after a fingerprint, face or PIN
  check, over this document's id and the hash of the document that was sent.

That shows the file and Etch's records agree. Etch publishes no root elsewhere, so on its own it can't rule out
a rewritten chain. A root saved separately right after one of these events (``fetch_signed`` returns the finalized
one), passed as ``--root``, shows that event's entry is the one Etch had then; this file can't link the other events
to it. The approver's name and key come from the file: ``--key`` checks the key against a fingerprint you hold.
Whose key it is rests on whoever confirmed the approver's enrollment code.

Events stamped since Etch hashed signer emails carry only ``email_hash``, keyed with a salt only Etch holds. The
file keeps the approver's hash as Etch gave it at export, but nothing offline can link it to the email, so for
those events the email comes from the file unchecked and the match rests on the name and the passkey.

The file contains the signed PDF in the clear, so it is written readable by this user only.
"""
from __future__ import annotations

import argparse
import asyncio
import base64
import hashlib
import json
import os
import sys
from dataclasses import asdict
from pathlib import Path
from typing import Any

import httpx

from .approvers import Approver, ApproverError, assent_home, get_approver, signed_by
from .assent_agent import (
    AssentError,
    _approval,
    _client,
    _email_hash,
    _get_chain,
    _get_proof,
    _urls,
    check_event,
    check_proof,
    fetch_signed,
    load_request,
)

FORMAT = "etch-assent-receipt/1"
ABOUT = ("Check with `etch-assent-receipt verify <file> --key <approver key sha256>`; it needs no network. It shows "
         "this file and Etch's records agree. Etch publishes no root elsewhere, so it can't rule out a rewritten chain; "
         "a root saved separately right after an event covers that event's entry. That the key is the approver's "
         "rests on whoever confirmed their enrollment code. On events with an email hash, the email is from this "
         "file and can't be checked offline.")


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _event_problems(events: list[dict[str, Any]], document_id: str) -> list[str]:
    problems = []
    for i, item in enumerate(events):
        event, proof = item["event"], item["proof"]
        label = f"event {i} ({event.get('event_type')})"
        if event.get("document_id") != document_id:
            problems.append(f"{label} is about a different document")
        if event.get("event_index") != i:
            problems.append(f"{label} is out of order")
        if event.get("parent_hash") != (events[i - 1]["event"].get("document_hash") if i else None):
            problems.append(f"{label} does not follow the event before it")
        if proof.get("record_id") != event.get("id"):
            problems.append(f"{label} names a different record from its proof")
        if not check_proof(proof, event["mmr_root"], event["document_hash"], document_id)["verified"]:
            problems.append(f"{label} does not recompute to its entry on the chain")
        elif (committed := check_event(proof, event)) is None:
            problems.append(f"{label} was recorded before Etch committed events to the chain, so its signer and "
                            "type can't be checked")
        elif not committed:
            problems.append(f"{label} is not the event the chain committed to")
    return problems


def verify_receipt(receipt: dict[str, Any], root: str | None = None, key: str | None = None) -> dict[str, Any]:
    """Check a receipt with no network. ``root``: a chain root saved separately; ``key``: the approver's key
    sha256 as you know it. Returns {ok, problems, ...} with what was shown."""
    try:
        return _verify(receipt, root.strip().lower() if root else None, key.strip().lower() if key else None)
    except (AttributeError, IndexError, KeyError, TypeError, ValueError) as exc:
        return {"ok": False, "problems": [f"not a readable receipt ({type(exc).__name__}: {exc})"]}


def _hashed(event: dict[str, Any]) -> bool:
    """Stamped since Etch hashed signer emails: the event names ``email_hash``, not the email."""
    return "email_hash" in (event.get("signer") or {})


def _verify(receipt: dict[str, Any], root: str | None, key: str | None) -> dict[str, Any]:
    if receipt.get("format") != FORMAT:
        return {"ok": False, "problems": [f"not an {FORMAT} file"]}
    document_id, events = receipt["document_id"], receipt["events"]
    pdf = base64.b64decode(receipt["signed_pdf"], validate=True)
    approver = Approver(**receipt["approver"])
    problems = _event_problems(events, document_id)

    plain = [item["event"] for item in events]
    if not plain or plain[0]["event_type"] != "uploaded":
        problems.append("the events do not start with the upload")
    sent = plain[0]["document_hash"] if plain else None
    finalized = next((e for e in reversed(plain) if e["event_type"] == "finalized"), None)
    if finalized is None:
        problems.append("the document was never finalized")
    elif _sha256(pdf) != finalized["document_hash"]:
        problems.append("the signed PDF is not the finalized document")

    if _sha256(base64.b64decode(approver.public_key, validate=True)) != approver.key_sha256:
        problems.append("the approver's public key does not match its fingerprint")
    if key and key != approver.key_sha256:
        problems.append("the approver's key is not the one you gave with --key")
    email_hash = receipt.get("approver_email_hash")  # from Etch at export; offline it can't be tied to the email
    signature = next((e for e in plain if e["event_type"] == "signed" and signed_by(approver, e, sent, email_hash)),
                     None)
    if signature is None:
        problems.append(f"no event is signed with {approver.name}'s passkey over the document sent")

    root_event = None
    if root:
        root_event = next((i for i, item in enumerate(events) if item["proof"]["mmr_root"] == root), None)
        if root_event is None:
            problems.append("the root you gave is not the chain root after any of these events")
    return {
        "ok": not problems, "problems": problems, "document_id": document_id, "title": receipt.get("title"),
        "events": len(events), "sent_sha256": sent, "signed_pdf_sha256": _sha256(pdf),
        "approver": {"name": approver.name, "email": approver.email, "organization": approver.organization,
                     "key_sha256": approver.key_sha256},
        "signed_record_id": signature["id"] if signature else None,
        "root_checked": bool(root), "root_event": root_event, "key_checked": bool(key),
        "email_checked": signature is not None and not _hashed(signature),
    }


async def export_receipt(
    document_id: str,
    output_path: str | Path,
    *,
    pdf_path: str | Path | None = None,
    api_url: str | None = None,
    client: httpx.AsyncClient | None = None,
) -> dict[str, Any]:
    """Gather the receipt for a request sent from this machine, check it as ``verify`` will, and write it."""
    if Path(document_id).name != document_id:
        raise AssentError(f"not a document id: {document_id}")
    req = load_request(document_id)
    if not req.approver_email:
        raise AssentError("this request named no approver, so there is no approver's passkey to show")
    path = Path(output_path).expanduser()
    if path.exists():
        raise AssentError(f"{path} already exists; pass another output path")
    pdf_path = Path(pdf_path).expanduser() if pdf_path else assent_home() / "signed" / f"{document_id}.pdf"
    _, api_url = _urls(req.base_url, api_url)
    client, owns = _client(client)
    try:
        if not pdf_path.exists():
            await fetch_signed(document_id, output_path=pdf_path, api_url=api_url, client=client)
        chain = await _get_chain(client, api_url, document_id)
        events = [{"event": e, "proof": (await _get_proof(client, api_url, e, document_id))[0]}
                  for e in chain["events"]]
        hashed = any(_hashed(item["event"]) for item in events if item["event"]["event_type"] == "signed")
        email_hash = await _email_hash(client, api_url, req.approver_email) if hashed else None
    finally:
        if owns:
            await client.aclose()
    _approval(req, [item["event"] for item in events], email_hash)  # raises NotApproved if the approver didn't sign
    try:
        approver = get_approver(req.approver_email)
    except ApproverError as exc:
        raise AssentError(str(exc)) from exc

    receipt = {
        "format": FORMAT,
        "document_id": document_id,
        "title": req.title,
        "signed_pdf": base64.b64encode(pdf_path.read_bytes()).decode(),
        "approver": asdict(approver),
        **({"approver_email_hash": email_hash} if email_hash else {}),
        "events": events,
        "about": ABOUT,
    }
    result = verify_receipt(receipt)
    if not result["ok"]:
        raise AssentError("the receipt does not check out: " + "; ".join(result["problems"]))
    path.parent.mkdir(parents=True, exist_ok=True)
    with os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w") as fh:
        json.dump(receipt, fh, indent=1)
    return {**result, "path": str(path)}


def report(result: dict[str, Any]) -> str:
    """What ``verify`` prints."""
    if not result["ok"]:
        return "\n".join([*(f"problem     {p}" for p in result["problems"]),
                          "", "FAILED: this receipt was altered or is incomplete"])
    a = result["approver"]
    unchecked = "" if result["email_checked"] else " (email not checked)"
    lines = [
        f"OK: {result['title'] or 'document'} ({result['document_id']})",
        f"approved    {a['name']} <{a['email']}>{unchecked}, {a['organization']}, with a fingerprint, face or PIN check",
        f"  passkey   key sha256 {a['key_sha256']}",
        f"  signed    this document id and the document sent, sha256 {result['sent_sha256']}",
        f"signed PDF  sha256 {result['signed_pdf_sha256']}, the finalized document",
        f"events      {result['events']}, in order, each recomputing to its entry on Etch's chain",
        "",
        "Checked offline. This shows the file and Etch's records agree.",
    ]
    if not result["root_checked"]:
        lines.append("Etch publishes no root elsewhere, so this can't rule out a rewritten chain. A root you saved "
                     "separately right after one of these events shows that event's entry is the one Etch had then: "
                     "pass it with --root.")
    else:
        lines.append(f"Your saved root is the chain root right after event {result['root_event']}: that entry is the "
                     "one Etch had when you saved the root. This file can't link the other events to it.")
    if result["key_checked"]:
        lines.append("The approver's key is the one you gave with --key.")
    else:
        lines.append(f"The approver's name and key come from this file. Compare the key sha256 with one you have "
                     f"from {a['name']}, or pass it with --key.")
    if not result["email_checked"]:
        lines.append(f"The email <{a['email']}> comes from this file and is not checked offline: the signed event "
                     "holds only Etch's salted hash of it, and only Etch has the salt. This rests on the name, the "
                     "passkey and the key's fingerprint.")
    lines.append(f"That the key is {a['name']}'s rests on whoever confirmed their enrollment code.")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="etch-assent-receipt", description=__doc__.split("\n")[0])
    sub = ap.add_subparsers(dest="command", required=True)
    exp = sub.add_parser("export", help="write the receipt for a request sent from this machine")
    exp.add_argument("document_id")
    exp.add_argument("-o", "--output", type=Path, help="default: ./<document_id>.receipt.json")
    exp.add_argument("--pdf", type=Path, help="the signed PDF, if it isn't where fetch_signed saves it")
    ver = sub.add_parser("verify", help="check a receipt; needs no network")
    ver.add_argument("file", type=Path)
    ver.add_argument("--root", help="a chain root you saved separately, right after one of the events")
    ver.add_argument("--key", help="the approver's key sha256, as you know it apart from this file")
    args = ap.parse_args(argv)

    if args.command == "export":
        try:
            done = asyncio.run(export_receipt(args.document_id, args.output or Path(
                f"{Path(args.document_id).name}.receipt.json"), pdf_path=args.pdf))
        except (AssentError, httpx.HTTPError) as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 1
        print(f"wrote {done['path']} (it contains the signed PDF; readable by you only)\n")
        print(report(done))
        return 0
    try:
        receipt = json.loads(args.file.read_text())
    except (OSError, ValueError) as exc:
        print(f"FAILED: can't read {args.file} ({exc})")
        return 1
    result = verify_receipt(receipt, args.root, args.key)
    print(report(result))
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
