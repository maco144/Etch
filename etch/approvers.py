"""The approvers a company trusts: whose passkey counts as whose approval.

The registry is a local file, ``$ETCH_ASSENT_HOME/approvers.json``. Etch's server never sees it, so Etch can't
add an approver, and neither can anyone who breaks into Etch. Whoever can write the file can, though: keep it
on the machine that enforces approvals, where the agents being approved have no write access.

``etch.enroll`` is the only thing here that adds people to it.
"""
from __future__ import annotations

import json
import os
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

from .passkey import PasskeyError, verify_passkey


class ApproverError(Exception):
    """No such approver, or the registry can't be used."""


@dataclass(frozen=True)
class Approver:
    name: str
    email: str
    organization: str
    credential_id: str  # base64
    public_key: str     # base64 SPKI
    key_sha256: str
    host: str           # a passkey only works on the site it was made on
    enrollment_id: str
    added_at: str


def assent_home() -> Path:
    return Path(os.environ.get("ETCH_ASSENT_HOME", Path.home() / ".etch" / "assent"))


def _path() -> Path:
    return assent_home() / "approvers.json"


def write_private(path: Path, value: Any) -> None:
    """Replace a JSON file in one step, readable by this user only."""
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    tmp = path.with_suffix(".partial")
    with os.fdopen(os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w") as fh:
        json.dump(value, fh, indent=2)
    tmp.replace(path)


def list_approvers() -> list[Approver]:
    try:
        return [Approver(**a) for a in json.loads(_path().read_text())]
    except FileNotFoundError:
        return []
    except (TypeError, ValueError) as exc:
        raise ApproverError(f"{_path()} is not a readable approver list") from exc


def get_approver(email: str) -> Approver:
    wanted = email.strip().lower()
    for approver in list_approvers():
        if approver.email == wanted:
            return approver
    raise ApproverError(f"{email} is not a registered approver. Register them with `etch-approvers invite`.")


def add_approver(approver: Approver) -> None:
    """Add someone, replacing any earlier passkey for the same email."""
    others = [a for a in list_approvers() if a.email != approver.email]
    write_private(_path(), [asdict(a) for a in [*others, approver]])


def remove_approver(email: str) -> Approver:
    """From now on their passkey approves nothing, including requests already sent."""
    gone = get_approver(email)
    write_private(_path(), [asdict(a) for a in list_approvers() if a != gone])
    return gone


def signed_by(approver: Approver, event: dict[str, Any], document_hash: str, email_hash: str | None) -> bool:
    """Did this approver's passkey sign ``document_hash`` in this ``signed`` event, after a fingerprint,
    face or PIN check? ``email_hash`` is what Etch stores for the approver's email (``/v1/assent/email-hash``);
    events stamped before Etch hashed emails carry the email itself."""
    signer = event.get("signer") or {}
    if event.get("document_hash") != document_hash:
        return False
    typed, wanted = (
        (signer["email_hash"], email_hash) if "email_hash" in signer else (signer.get("email"), approver.email))
    if wanted is None or (signer.get("name"), typed) != (approver.name, wanted):
        return False
    try:
        result = verify_passkey(event)
    except PasskeyError:
        return False
    return result.key_sha256 == approver.key_sha256 and result.user_verified
