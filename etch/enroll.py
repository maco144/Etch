"""Register an approver's passkey, once, so later approvals can be tied to that person.

    admin:    etch-approvers invite "Dana Ruiz" dana@example.com --org "Acme Glass"   → a private link
    approver: opens the link, makes a passkey on their own device, sees a 12-character code
    admin:    asks the approver for the code, in person or on a call they placed
              etch-approvers confirm <invite id> <code>

The invite and the reply travel through Assent's encrypted store, so Etch can't read them. The code is what
makes this safe if the link leaks: it is derived from the new public key, so someone else's passkey gives a
different code. The admin's word that the code came from Dana is what ties the key to Dana.
"""
from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import secrets
import sys
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import httpx
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from .approvers import (
    Approver,
    ApproverError,
    add_approver,
    assent_home,
    list_approvers,
    remove_approver,
    write_private,
)
from .assent_agent import (
    AssentError,
    _api_error,
    _client,
    _urls,
    b64url,
    b64url_decode,
    build_sign_link,
    decrypt,
    encrypt,
)
from .passkey import PasskeyError, verify_statement

INVITE_TYPE = "etch-assent-approver-invite/1"
REGISTRATION_TYPE = "etch-assent-approver/1"
_CODE_ALPHABET = "0123456789ABCDEFGHJKMNPQRSTVWXYZ"  # no I, L, O or U: easy to read out


def approver_code(enrollment_id: str, public_key: str) -> str:
    """60 bits of the key's hash. Must match ``approverCode`` in assent-app/src/lib/enroll.ts."""
    digest = hashlib.sha256(f"{enrollment_id}:{public_key}".encode()).digest()
    code = "".join(_CODE_ALPHABET[b % 32] for b in digest[:12])
    return "-".join((code[:4], code[4:8], code[8:]))


def _plain_code(code: str) -> str:
    return "".join(code.upper().replace("O", "0").replace("I", "1").replace("L", "1").replace("-", " ").split())


def _invite_path(enrollment_id: str) -> Path:
    return assent_home() / "invites" / f"{Path(enrollment_id).name}.json"


def _load_invite(enrollment_id: str) -> dict[str, Any]:
    try:
        return json.loads(_invite_path(enrollment_id).read_text())
    except FileNotFoundError:
        raise AssentError(f"no invite {enrollment_id} on this machine") from None


async def invite_approver(name: str, email: str, organization: str, *, base_url: str | None = None,
                          api_url: str | None = None, client: httpx.AsyncClient | None = None) -> dict[str, str]:
    """Create an invite. Returns ``enrollment_id`` and ``url``; send the url to that person privately."""
    name, email, organization = name.strip(), email.strip().lower(), organization.strip()
    if not (name and organization and "@" in email):
        raise AssentError("an approver needs a name, an email address and a company")
    base_url, api_url = _urls(base_url, api_url)
    invite = {"type": INVITE_TYPE, "organization": organization, "name": name, "email": email}
    key = AESGCM.generate_key(bit_length=256)
    client, owns = _client(client)
    try:
        res = await client.post(f"{api_url}/v1/assent/document", content=encrypt(json.dumps(invite).encode(), key),
                                headers={"Content-Type": "application/octet-stream"})
        if res.status_code != 200:
            raise _api_error(res, "invite upload")
    finally:
        if owns:
            await client.aclose()
    enrollment_id = res.json()["document_id"]
    url = build_sign_link(base_url, enrollment_id, b64url(key), res.json()["write_token"], page="enroll")
    write_private(_invite_path(enrollment_id), {**invite, "base_url": base_url, "key": b64url(key)})
    return {"enrollment_id": enrollment_id, "url": url}


async def _registration(enrollment_id: str, api_url: str | None, client: httpx.AsyncClient | None) -> Approver | None:
    """The passkey the invite's holder registered, checked, or None if they haven't yet."""
    invite = _load_invite(enrollment_id)
    _, api_url = _urls(invite["base_url"], api_url)
    client, owns = _client(client)
    try:
        res = await client.get(f"{api_url}/v1/assent/document/{enrollment_id}")
    finally:
        if owns:
            await client.aclose()
    if res.status_code != 200:
        raise _api_error(res, "invite lookup")
    try:
        reply = json.loads(decrypt(res.content, b64url_decode(invite["key"])))
        if reply["type"] == INVITE_TYPE:
            return None
        passkey, credential_id = reply["passkey"], reply["credential_id"]
        if not isinstance(credential_id, str):
            raise TypeError("credential_id")
        result = verify_statement(passkey, {
            "type": REGISTRATION_TYPE, "enrollment_id": enrollment_id,
            **{k: invite[k] for k in ("organization", "name", "email")}})
    except (KeyError, TypeError, ValueError) as exc:  # PasskeyError is a ValueError
        why = str(exc) if isinstance(exc, PasskeyError) else "it is malformed"
        raise AssentError(f"the registration that came back can't be trusted: {why}. Send a new invite.") from exc
    host = urlsplit(invite["base_url"]).hostname
    if urlsplit(result.origin).hostname != host:
        raise AssentError(f"the passkey was made on {result.origin}, not {host}. Send a new invite.")
    if not result.user_verified:
        raise AssentError("the device didn't check a fingerprint, face or PIN. Send a new invite and use one that does.")
    return Approver(
        name=invite["name"], email=invite["email"], organization=invite["organization"], credential_id=credential_id,
        public_key=passkey["public_key"], key_sha256=result.key_sha256, host=host, enrollment_id=enrollment_id,
        added_at=datetime.now(UTC).isoformat())


async def has_registered(enrollment_id: str, *, api_url: str | None = None,
                         client: httpx.AsyncClient | None = None) -> bool:
    """Has someone used the invite? It doesn't say who: only the code does."""
    return await _registration(enrollment_id, api_url, client) is not None


async def confirm_approver(enrollment_id: str, code: str, *, api_url: str | None = None,
                           client: httpx.AsyncClient | None = None) -> Approver:
    """Trust the registered passkey, if ``code`` is the one the approver reads out from their own screen."""
    approver = await _registration(enrollment_id, api_url, client)
    if approver is None:
        raise AssentError("nobody has used this invite yet")
    if not secrets.compare_digest(_plain_code(code).encode(), _plain_code(
            approver_code(enrollment_id, approver.public_key)).encode()):
        raise AssentError("that code doesn't match the passkey that was registered. If the approver read it "
                          "correctly, someone else used the link: send a new invite.")
    add_approver(approver)
    _invite_path(enrollment_id).unlink()
    return approver


# ---------------------------------------------------------------------------
# etch-approvers
# ---------------------------------------------------------------------------

async def _run(args: argparse.Namespace) -> str:
    if args.command == "invite":
        invite = await invite_approver(args.name, args.email, args.org, base_url=args.base_url)
        return (f"Send this link to {args.name} privately:\n\n  {invite['url']}\n\n"
                f"They will see a code. Ask them for it in person or on a call you place, then run:\n\n"
                f"  etch-approvers confirm {invite['enrollment_id']} CODE")
    if args.command == "confirm":
        a = await confirm_approver(args.invite, args.code)
        return f"{a.name} <{a.email}> can now approve for {a.organization}."
    if args.command == "remove":
        a = remove_approver(args.email)
        return f"{a.name} <{a.email}> can no longer approve anything, including requests already sent."
    rows = [f"{a.name} <{a.email}>  {a.organization}  added {a.added_at[:10]}  key {a.key_sha256[:16]}"
            for a in list_approvers()]
    return "\n".join(rows) or "No approvers yet. Add one with `etch-approvers invite`."


def main() -> None:
    ap = argparse.ArgumentParser(prog="etch-approvers", description="Register who may approve, by passkey.")
    sub = ap.add_subparsers(dest="command", required=True)
    p = sub.add_parser("invite", help="make a link for one person to register their passkey")
    p.add_argument("name")
    p.add_argument("email")
    p.add_argument("--org", required=True, help="your company, shown to the approver")
    p.add_argument("--base-url", help="Assent site to register on (default: ETCH_ASSENT_BASE_URL or assent.to)")
    p = sub.add_parser("confirm", help="trust a registered passkey, using the code its owner reads to you")
    p.add_argument("invite")
    p.add_argument("code")
    sub.add_parser("list", help="show registered approvers")
    sub.add_parser("remove", help="stop trusting someone's passkey").add_argument("email")
    try:
        print(asyncio.run(_run(ap.parse_args())))
    except (AssentError, ApproverError, httpx.HTTPError) as exc:
        sys.exit(f"etch-approvers: {exc}")


if __name__ == "__main__":
    main()
