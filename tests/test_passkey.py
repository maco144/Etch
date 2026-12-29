"""Passkey signatures on Assent events: etch.passkey, and its use by the stamp endpoint and fetch_signed.

`sign_event` is a software authenticator. The fixture at assent-app/src/lib/__fixtures__/passkey-events.json
was made with it, and lib/passkey.test.ts checks the same events in TypeScript.
"""
from __future__ import annotations

import base64
import copy
import hashlib
import json
from pathlib import Path

import pytest
from cryptography.hazmat.primitives.asymmetric import ec, padding, rsa
from cryptography.hazmat.primitives.hashes import SHA256
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat

from etch import assent_agent as agent
from etch.assent_api import email_hash
from etch.passkey import STATEMENT_TYPE, PasskeyError, verify_passkey

from .test_assent_agent import _fetch, _recipient, _send, _stamp, http  # noqa: F401

FIXTURE = Path(__file__).parents[1] / "assent-app/src/lib/__fixtures__/passkey-events.json"


def b64(data: bytes) -> str:
    return base64.b64encode(data).decode()


def sign_event(event: dict, key=None, *, origin="https://assent.to", rp_host=None, flags=0x05,
               kind="webauthn.get", statement: dict | None = None) -> dict:
    """Return a copy of ``event`` signed the way Sign.tsx and an authenticator would."""
    key = key or ec.generate_private_key(ec.SECP256R1())
    signer = event["signer"]
    hashed = signer.get("email_hash") or (email_hash(signer["email"]) if signer.get("email") else None)
    text = json.dumps(statement or {
        "type": STATEMENT_TYPE, "document_id": event["document_id"], "document_hash": event["document_hash"],
        "name": signer.get("name"), "email_hash": hashed}, ensure_ascii=False, separators=(",", ":"))
    challenge = base64.urlsafe_b64encode(hashlib.sha256(text.encode()).digest()).rstrip(b"=").decode()
    client = json.dumps({"type": kind, "challenge": challenge, "origin": origin, "crossOrigin": False}).encode()
    host = rp_host or origin.split("//")[1].split(":")[0]
    auth = hashlib.sha256(host.encode()).digest() + bytes([flags]) + b"\0\0\0\1"
    message = auth + hashlib.sha256(client).digest()
    signature = (key.sign(message, padding.PKCS1v15(), SHA256()) if isinstance(key, rsa.RSAPrivateKey)
                 else key.sign(message, ec.ECDSA(SHA256())))
    spki = key.public_key().public_bytes(Encoding.DER, PublicFormat.SubjectPublicKeyInfo)
    return {**event, "signer": {**signer, "passkey": {
        "statement": text, "public_key": b64(spki), "client_data_json": b64(client),
        "authenticator_data": b64(auth), "signature": b64(signature)}}}


EVENT = {
    "document_id": "doc_passkey", "event_type": "signed", "event_index": 1, "document_hash": "ab" * 32,
    "parent_hash": "ab" * 32,
    "signer": {"method": "webauthn", "credential_id": "Y3JlZA==", "name": "Zoë Ruiz", "email_hash": "e1" * 32},
}


@pytest.mark.parametrize("make_key", [
    lambda: ec.generate_private_key(ec.SECP256R1()),
    lambda: rsa.generate_private_key(public_exponent=65537, key_size=2048),
], ids=["ES256", "RS256"])
def test_valid_signatures_verify(make_key):
    result = verify_passkey(sign_event(EVENT, make_key()))
    assert (result.user_verified, result.origin) == (True, "https://assent.to")


def test_the_same_passkey_is_recognisable_and_touch_only_is_reported():
    key = ec.generate_private_key(ec.SECP256R1())
    a, b = verify_passkey(sign_event(EVENT, key)), verify_passkey(sign_event(EVENT, key, flags=0x01))
    assert a.key_sha256 == b.key_sha256 != verify_passkey(sign_event(EVENT)).key_sha256
    assert b.user_verified is False


@pytest.mark.parametrize("change", [
    {"document_id": "doc_other"},  # lifted onto another record for the same PDF
    {"document_hash": "cd" * 32},
    {"signer": {"name": "Mallory"}},
    {"signer": {"email_hash": None}},
    {"signer": {"email_hash": "e2" * 32}},
])
def test_a_signature_covers_the_document_and_the_name(change):
    event = sign_event(EVENT)
    signer = {**event["signer"], **change.pop("signer", {})}
    with pytest.raises(PasskeyError, match="different document or signer"):
        verify_passkey({**event, **change, "signer": signer})


@pytest.mark.parametrize("bad", [
    {"kind": "webauthn.create"}, {"flags": 0x00}, {"rp_host": "evil.example"},
    {"key": ec.generate_private_key(ec.SECP384R1())},
    {"key": rsa.generate_private_key(public_exponent=65537, key_size=1024)},
    {"statement": {"type": "something-else"}},
], ids=["create", "nobody-present", "other-site", "P-384", "RSA-1024", "other-statement"])
def test_wrong_kinds_of_signature_are_refused(bad):
    bad = dict(bad)
    with pytest.raises(PasskeyError):
        verify_passkey(sign_event(EVENT, bad.pop("key", None), **bad))


@pytest.mark.parametrize("field", ["statement", "public_key", "client_data_json", "authenticator_data", "signature"])
@pytest.mark.parametrize("junk", [None, "", "!!", "AAAA", 7, [], "null", "é"])
def test_junk_is_a_passkey_error_and_nothing_else(field, junk):
    event = sign_event(EVENT)
    event["signer"]["passkey"][field] = junk
    with pytest.raises(PasskeyError):
        verify_passkey(event)


def test_another_keys_signature_fails():
    event, other = sign_event(EVENT), sign_event(EVENT)
    event["signer"]["passkey"]["public_key"] = other["signer"]["passkey"]["public_key"]
    with pytest.raises(PasskeyError, match="not valid"):
        verify_passkey(event)


def test_shared_fixture_still_verifies():
    events = json.loads(FIXTURE.read_text())
    for event in events:
        verify_passkey(event)
    # the old events name the email itself; they stay on the chain as they are and still verify
    assert {json.loads(e["signer"]["passkey"]["statement"])["type"] for e in events} == {
        "etch-assent-passkey/1", STATEMENT_TYPE}


def test_an_old_statement_covers_the_plain_email():
    old = next(e for e in json.loads(FIXTURE.read_text()) if "email" in e["signer"])
    with pytest.raises(PasskeyError, match="different document or signer"):
        verify_passkey({**old, "signer": {**old["signer"], "email": "other@example.com"}})


class TestStampAndFetch:
    async def _signed(self, client, tamper=None):
        req = await _send(client, text="Approve it.")
        await _recipient(client, req, stop_after="created")
        signer = {k: v for k, v in EVENT["signer"].items() if k != "email_hash"} | {"email": "Zoe@Example.com "}
        event = sign_event({**EVENT, "signer": signer, "document_id": req.document_id, "document_hash": req.document_hash,
                            "parent_hash": req.document_hash, "event_index": 2, "kind": "assent.event",
                            "schema_version": 1})
        if tamper:
            tamper(event)
        return req, event

    async def test_a_bad_passkey_never_reaches_the_chain(self, http):  # noqa: F811
        client, _ = http
        req, event = await self._signed(client, lambda e: e["signer"].update(name="Mallory"))
        res = await client.post("/v1/assent/stamp", json=event)
        assert res.status_code == 422 and "different document or signer" in res.json()["detail"]
        assert (await client.get(f"/v1/assent/chain/{req.document_id}")).json()["event_count"] == 2

    @pytest.mark.parametrize("old_client", [False, True])
    async def test_fetch_reports_the_passkey(self, http, monkeypatch, old_client):  # noqa: F811
        client, _ = http

        def drop_proof(event):
            event["signer"]["attestation"] = event["signer"].pop("passkey")["signature"]
        req, event = await self._signed(client, drop_proof if old_client else None)
        res = await client.post("/v1/assent/stamp", json=event)
        assert res.status_code == 200, res.text
        frag_key = agent.b64url_decode(agent.load_request(req.document_id).key)
        pdf = agent.decrypt((await client.get(f"/v1/assent/document/{req.document_id}")).content, frag_key) + b"%ok"
        await _stamp(client, req.document_id, 3, "finalized", hashlib.sha256(pdf).hexdigest(), req.document_hash)
        await client.put(f"/v1/assent/document/{req.document_id}", content=agent.encrypt(pdf, frag_key), headers={
            "X-Assent-Write-Token": agent.load_request(req.document_id).write_token})

        signature = (await _fetch(client, req.document_id))["signatures"][0]
        assert signature["passkey"]["verified"] is not old_client
        assert signature["signer_on_chain"] is True
        assert "statement" not in json.dumps(signature)

    async def test_the_chain_keeps_a_salted_hash_of_the_email_not_the_email(self, http):  # noqa: F811
        client, _ = http
        req, event = await self._signed(client)
        res = await client.post("/v1/assent/stamp", json=event)
        assert res.status_code == 200, res.text
        assert res.json()["signer"]["email_hash"] == email_hash("zoe@example.com")
        assert res.json()["signer"]["email_hash"] != hashlib.sha256(b"zoe@example.com").hexdigest()  # salted
        chain = await client.get(f"/v1/assent/chain/{req.document_id}")
        proof = await client.get(f"/v1/assent/records/{res.json()['id']}/proof")
        for text in (res.text, chain.text, proof.text):
            assert "example.com" not in text.lower()
        verify_passkey(chain.json()["events"][-1])  # anyone can still check the stored signature
        hashed = await client.post("/v1/assent/email-hash", json={"email": "ZOE@example.com"})
        assert hashed.json()["email_hash"] == res.json()["signer"]["email_hash"]

    async def test_an_old_statement_without_email_cannot_vouch_for_a_new_one(self, http):  # noqa: F811
        client, _ = http
        req, event = await self._signed(client)
        stmt = {"type": "etch-assent-passkey/1", "document_id": req.document_id,
                "document_hash": req.document_hash, "name": "Zoë Ruiz", "email": None}
        event = sign_event({**event, "signer": {**event["signer"], "email": "ceo@example.com"}}, statement=stmt)
        res = await client.post("/v1/assent/stamp", json=event)
        assert res.status_code == 422 and "reload" in res.json()["detail"]

    @pytest.mark.parametrize("email", [["a@b.co"], "x" * 321])
    async def test_an_email_that_is_not_one_is_refused(self, http, email):  # noqa: F811
        client, _ = http
        _, event = await self._signed(client)
        event["signer"]["email"] = email
        assert (await client.post("/v1/assent/stamp", json=event)).status_code == 422

    @pytest.mark.parametrize("email", ["", " ", "\t "])
    async def test_no_hash_for_a_blank_email(self, http, email):  # noqa: F811
        # stamp stores no hash for a blank email, so a statement naming one could never verify
        client, _ = http
        assert (await client.post("/v1/assent/email-hash", json={"email": email})).status_code == 422

    async def test_email_hash_lookups_are_slow_to_guess_with(self, http):  # noqa: F811
        from etch.assent_api import EMAIL_HASHES_PER_WINDOW
        client, _ = http
        codes = [(await client.post("/v1/assent/email-hash", json={"email": f"{i}@x.co"})).status_code
                 for i in range(EMAIL_HASHES_PER_WINDOW + 1)]
        assert codes == [200] * EMAIL_HASHES_PER_WINDOW + [429]

    @pytest.mark.parametrize("statement", ["plain-email", "client-hash"])
    async def test_a_plain_email_or_a_clients_own_hash_never_reaches_the_chain(self, http, statement):  # noqa: F811
        client, _ = http
        req, event = await self._signed(client)
        if statement == "plain-email":  # a tab opened before this shipped signs the v1 statement
            stmt = {"type": "etch-assent-passkey/1", "document_id": req.document_id,
                    "document_hash": req.document_hash, "name": "Zoë Ruiz", "email": "zoe@example.com"}
            event = sign_event({**event, "signer": {**event["signer"], "email": "zoe@example.com"}}, statement=stmt)
        else:
            event["signer"]["email_hash"] = email_hash("zoe@example.com")
        res = await client.post("/v1/assent/stamp", json=event)
        assert res.status_code == 422, res.text
        assert (await client.get(f"/v1/assent/chain/{req.document_id}")).json()["event_count"] == 2

    async def test_without_a_salt_no_email_is_stored(self, http, monkeypatch):  # noqa: F811
        client, _ = http
        req, event = await self._signed(client)
        monkeypatch.delenv("ETCH_ASSENT_EMAIL_SALT")
        assert (await client.post("/v1/assent/stamp", json=event)).status_code == 503
        assert (await client.post("/v1/assent/email-hash", json={"email": "a@b.c"})).status_code == 503
        assert (await client.get(f"/v1/assent/chain/{req.document_id}")).json()["event_count"] == 2

    async def test_drawn_signatures_have_no_passkey(self, http):  # noqa: F811
        client, _ = http
        req = await _send(client, text="x")
        await _recipient(client, req)
        assert (await _fetch(client, req.document_id))["signatures"][0]["passkey"] is None

    def test_a_server_serving_a_bad_passkey_is_refused(self):
        event = copy.deepcopy(sign_event(EVENT))
        event["signer"]["name"] = "Mallory"
        with pytest.raises(agent.AssentError, match="passkey check failed"):
            agent._passkey_summary({**event, "id": "rec_x"})
