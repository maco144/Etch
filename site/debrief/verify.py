#!/usr/bin/env python3
"""Check a debrief against its Etch receipt, offline. Python standard library only.

    python verify.py debrief.json receipt.json --root <chain root you were given separately>

Without --root this only shows the two files agree with each other. Someone could rewrite both.
A root you got separately is what catches them.
"""
import argparse
import hashlib
import json
import sys
from datetime import datetime, timezone
from pathlib import Path


def sha256(data):
    return hashlib.sha256(data.encode() if isinstance(data, str) else data).hexdigest()


def problems(debrief: bytes, proof: dict, root: str | None = None) -> list[str]:
    found = []
    if json.loads(proof["payload_json"]).get("record_hash") != sha256(debrief):
        found.append("the debrief is not the one that was stamped")
    if sha256(proof["payload_json"]) != proof["payload_hash"]:
        found.append("the receipt's contents were altered")
    if sha256(f"{proof['prev_root']}:record_commit:{proof['payload_hash']}:{proof['timestamp']}") != proof["leaf_hash"]:
        found.append("the receipt's chain entry does not recompute")
    if sha256(f"{proof['prev_root']}:{proof['leaf_hash']}") != proof["mmr_root"]:
        found.append("the receipt's chain root does not recompute")
    if root and proof["mmr_root"] != root:
        found.append("the receipt does not lead to the chain root you were given")
    return found


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("debrief", type=Path)
    ap.add_argument("receipt", type=Path)
    ap.add_argument("--root", help="chain root you received separately from these files")
    args = ap.parse_args()
    try:
        proof = json.loads(args.receipt.read_text())
        found = problems(args.debrief.read_bytes(), proof, args.root)
        when = datetime.fromtimestamp(proof["timestamp"], timezone.utc)
    except (OSError, KeyError, TypeError, ValueError, AttributeError) as exc:
        print(f"FAILED: could not read the files ({type(exc).__name__}: {exc})")
        return 1
    for p in found:
        print(f"problem  {p}")
    if found:
        print("\nFAILED: altered since it was stamped")
        return 1
    print(f"OK: unaltered since {when:%Y-%m-%d %H:%M:%S} UTC")
    if not args.root:
        print("No --root given, so this only shows the two files agree with each other.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
