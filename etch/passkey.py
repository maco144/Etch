"""Verify the passkey (WebAuthn) signature on an Assent event.

The signer's device signs a statement naming the document, its hash, the name shown with the signature
and the salted hash of the signer's email. Statements made before the hash (``/1``) name the email
itself. Everything needed to check it travels in the event's ``signer.passkey``:

    statement            the JSON text that was signed, exactly as signed
    public_key           base64 SPKI, from when the passkey was created
    client_data_json     base64; its challenge is SHA256(statement)
    authenticator_data   base64; its first 32 bytes are SHA256(site host name)
    signature            base64, over authenticator_data + SHA256(client_data_json)

What a valid signature proves: whoever holds this private key signed this statement. It does not prove who
that is, or that the key lives in hardware, because Assent asks for no attestation.
"""
from __future__ import annotations

import base64
import hashlib
import json
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlsplit

from cryptography.exceptions import InvalidSignature, UnsupportedAlgorithm
from cryptography.hazmat.primitives.asymmetric import ec, padding, rsa
from cryptography.hazmat.primitives.hashes import SHA256
from cryptography.hazmat.primitives.serialization import load_der_public_key

STATEMENT_TYPE = "etch-assent-passkey/2"  # names the signer's email_hash (see assent_api.email_hash)
STATEMENT_TYPE_V1 = "etch-assent-passkey/1"  # named the plain email; only events stamped before the hash have it
_USER_PRESENT, _USER_VERIFIED = 0x01, 0x04


class PasskeyError(ValueError):
    """The passkey signature is malformed, invalid, or about something else."""


@dataclass(frozen=True)
class PasskeyResult:
    key_sha256: str      # fingerprint of the public key, to recognise the same passkey again
    user_verified: bool  # the device reported a fingerprint, face or PIN check, not just a touch
    origin: str          # the site the signer was on, as their browser reported it


def _b64(value: Any) -> bytes:
    return base64.b64decode(value, validate=True)


def verify_passkey(event: dict[str, Any]) -> PasskeyResult:
    """Check ``event["signer"]["passkey"]`` against the event it is attached to. Raises PasskeyError."""
    signer = event.get("signer") or {}
    passkey = signer.get("passkey")
    expected = {"document_id": event["document_id"], "document_hash": event["document_hash"],
                "name": signer.get("name")}
    if statement_type(passkey) == STATEMENT_TYPE_V1:
        expected = {"type": STATEMENT_TYPE_V1, **expected, "email": signer.get("email")}
    else:
        expected = {"type": STATEMENT_TYPE, **expected, "email_hash": signer.get("email_hash")}
    return verify_statement(passkey, expected)


def statement_type(passkey: Any) -> Any:
    try:
        return json.loads(passkey["statement"]).get("type")
    except (AttributeError, KeyError, TypeError, ValueError):
        return None  # malformed; verify_statement says so


def verify_statement(passkey: Any, expected: dict[str, Any]) -> PasskeyResult:
    """Check that ``passkey`` is a valid signature over exactly the ``expected`` statement."""
    try:
        return _verify(passkey, expected)
    except PasskeyError:
        raise
    except InvalidSignature:
        raise PasskeyError("the passkey signature is not valid") from None
    except (AttributeError, IndexError, KeyError, TypeError, ValueError, UnsupportedAlgorithm) as exc:
        raise PasskeyError(f"the passkey data is malformed ({type(exc).__name__})") from exc


def _verify(passkey: dict[str, Any], expected: dict[str, Any]) -> PasskeyResult:
    if json.loads(passkey["statement"]) != expected:
        raise PasskeyError("the passkey signed a different document or signer")

    client_data_json, authenticator_data = _b64(passkey["client_data_json"]), _b64(passkey["authenticator_data"])
    client_data = json.loads(client_data_json)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(passkey["statement"].encode()).digest()).rstrip(b"=").decode()
    if client_data["type"] != "webauthn.get" or client_data["challenge"] != challenge:
        raise PasskeyError("the passkey signed something other than its statement")
    host = urlsplit(client_data["origin"]).hostname or ""
    if authenticator_data[:32] != hashlib.sha256(host.encode()).digest():
        raise PasskeyError("the passkey belongs to a different site from the one it was used on")
    flags = authenticator_data[32]
    if not flags & _USER_PRESENT:
        raise PasskeyError("the passkey was used without anyone present")

    der = _b64(passkey["public_key"])
    key, signature = load_der_public_key(der), _b64(passkey["signature"])
    signed = authenticator_data + hashlib.sha256(client_data_json).digest()
    if isinstance(key, ec.EllipticCurvePublicKey) and isinstance(key.curve, ec.SECP256R1):
        key.verify(signature, signed, ec.ECDSA(SHA256()))
    elif isinstance(key, rsa.RSAPublicKey) and key.key_size >= 2048:
        key.verify(signature, signed, padding.PKCS1v15(), SHA256())
    else:
        raise PasskeyError("the passkey uses a key type Assent does not accept")
    return PasskeyResult(hashlib.sha256(der).hexdigest(), bool(flags & _USER_VERIFIED), client_data["origin"])
