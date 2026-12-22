"""Registered approvers: enrolment, and approvals that only one person's passkey can give."""
from __future__ import annotations

import hashlib
import json
import stat
import subprocess
import sys
from urllib.parse import parse_qs, urlsplit

import pytest
from cryptography.hazmat.primitives.asymmetric import ec

from etch import approvers, enroll
from etch import assent_agent as agent

from .test_assent_agent import _fetch, _stamp, http  # noqa: F401
from .test_passkey import FIXTURE, sign_event

BASE = "https://assent.to"
DANA = ("Dana Ruiz", "dana@example.com", "Acme Glass")


def new_key():
    return ec.generate_private_key(ec.SECP256R1())


def _link(url: str) -> tuple[str, dict[str, str]]:
    parts = urlsplit(url)
    return parts.path.rsplit("/", 1)[-1], {k: v[0] for k, v in parse_qs(parts.fragment).items()}


async def use_invite(client, url: str, key, *, change=None, **sign) -> str:
    """Play Enroll.tsx: open the invite, sign the statement, send it back. Returns the code on screen."""
    enrollment_id, frag = _link(url)
    secret = agent.b64url_decode(frag["key"])
    found = json.loads(agent.decrypt((await client.get(f"/v1/assent/document/{enrollment_id}")).content, secret))
    if "passkey" in found:  # someone got here first; they saw the same invite
        found = json.loads(found["passkey"]["statement"])
    statement = {**{k: found[k] for k in ("organization", "name", "email")},
                 "type": enroll.REGISTRATION_TYPE, "enrollment_id": enrollment_id, **(change or {})}
    event = sign_event({"document_id": "", "document_hash": "", "signer": {}}, key, statement=statement, **sign)
    passkey = event["signer"]["passkey"]
    reply = {"type": enroll.REGISTRATION_TYPE, "credential_id": "Y3JlZA==", "passkey": passkey}
    res = await client.put(f"/v1/assent/document/{enrollment_id}", content=agent.encrypt(
        json.dumps(reply).encode(), secret), headers={"X-Assent-Write-Token": frag["wt"]})
    assert res.status_code == 204
    return enroll.approver_code(enrollment_id, passkey["public_key"])


async def _invite(client, who=DANA, base=BASE):
    return await enroll.invite_approver(*who, base_url=base, api_url="http://testserver", client=client)


async def _confirm(client, invite, code):
    return await enroll.confirm_approver(invite["enrollment_id"], code, api_url="http://testserver", client=client)


async def register(client, key, who=DANA):
    invite = await _invite(client, who)
    return await _confirm(client, invite, await use_invite(client, invite["url"], key))


async def sign_request(client, req, key=None, *, name=DANA[0], email=DANA[1], signs=None, **how) -> None:
    """Play Sign.tsx through to the encrypted return. ``key`` None draws the signature instead."""
    doc, frag = _link(req.sign_url)
    secret = agent.b64url_decode(frag["key"])
    pdf = agent.decrypt((await client.get(f"/v1/assent/document/{doc}")).content, secret)
    digest = signs or hashlib.sha256(pdf).hexdigest()
    await _stamp(client, doc, 1, "created", req.document_hash, req.document_hash)
    event = {"document_id": doc, "event_type": "signed", "event_index": 2, "document_hash": digest,
             "parent_hash": req.document_hash,
             "signer": {"method": "webauthn" if key else "drawn", "name": name, "email": email}}
    res = await client.post("/v1/assent/stamp", json=sign_event(event, key, **how) if key else event)
    assert res.status_code == 200, res.text
    done = pdf + b"%signed"
    await _stamp(client, doc, 3, "finalized", hashlib.sha256(done).hexdigest(), digest)
    await client.put(f"/v1/assent/document/{doc}", content=agent.encrypt(done, secret),
                     headers={"X-Assent-Write-Token": frag["wt"]})


async def _ask(client, **kw):
    return await agent.request_signature(text="Raise zone 2 to 378 F.", approver=DANA[1], base_url=BASE,
                                         api_url="http://testserver", client=client, **kw)


class TestEnrolment:
    async def test_register_then_list_and_remove(self, http, tmp_path):  # noqa: F811
        client, _ = http
        invite = await _invite(client, ("Dana Ruiz", " Dana@Example.com ", "Acme Glass"))
        status = enroll.has_registered(invite["enrollment_id"], api_url="http://testserver", client=client)
        assert await status is False
        with pytest.raises(agent.AssentError, match="nobody has used"):
            await _confirm(client, invite, "x")
        code = await use_invite(client, invite["url"], new_key())
        assert approvers.list_approvers() == []  # used is not trusted
        dana = await _confirm(client, invite, code.lower().replace("-", " "))
        assert (dana.email, dana.host) == ("dana@example.com", "assent.to")
        assert approvers.list_approvers() == [dana] == [approvers.get_approver("DANA@example.com")]
        assert stat.S_IMODE((tmp_path / "agent" / "approvers.json").stat().st_mode) == 0o600
        approvers.remove_approver(dana.email)
        assert approvers.list_approvers() == []

    async def test_a_stolen_link_gives_a_different_code(self, http):  # noqa: F811
        client, _ = http
        invite = await _invite(client)
        real = await use_invite(client, invite["url"], new_key())
        stolen = await use_invite(client, invite["url"], new_key())
        assert real != stolen
        with pytest.raises(agent.AssentError, match="doesn't match"):
            await _confirm(client, invite, real)
        assert approvers.list_approvers() == []

    @pytest.mark.parametrize("kw", [
        {"change": {"name": "Mallory"}}, {"change": {"enrollment_id": "other"}}, {"change": {"organization": "Evil"}},
        {"flags": 0x01}, {"origin": "https://evil.example"}, {"kind": "webauthn.create"},
    ], ids=["name", "invite", "company", "no-pin", "site", "kind"])
    async def test_bad_registrations_are_refused(self, http, kw):  # noqa: F811
        client, _ = http
        invite = await _invite(client)
        code = await use_invite(client, invite["url"], new_key(), **kw)
        with pytest.raises(agent.AssentError, match="Send a new invite"):
            await _confirm(client, invite, code)

    async def test_a_new_passkey_replaces_the_old_one(self, http):  # noqa: F811
        client, _ = http
        first, second = await register(client, new_key()), await register(client, new_key())
        assert first != second and approvers.list_approvers() == [second]

    async def test_etch_cannot_read_the_invite(self, http, tmp_path):  # noqa: F811
        client, _ = http
        await _invite(client)
        stored = b"".join(p.read_bytes() for p in (tmp_path / "docs").iterdir())
        assert b"dana" not in stored.lower() and b"Acme" not in stored

    def test_code_matches_typescript(self):
        key = json.loads(FIXTURE.read_text())[0]["signer"]["passkey"]["public_key"]
        want = json.loads(FIXTURE.with_name("approver-code.json").read_text())
        assert enroll.approver_code(want["enrollment_id"], key) == want["code"]


class TestApproval:
    async def test_the_approver_can_approve(self, http):  # noqa: F811
        client, _ = http
        key = new_key()
        dana = await register(client, key)
        req = await _ask(client)
        hint = json.loads(agent.b64url_decode(_link(req.sign_url)[1]["approver"]))
        assert hint == {"name": dana.name, "email": dana.email, "credential_id": dana.credential_id,
                        "public_key": dana.public_key}
        await sign_request(client, req, key)
        got = (await _fetch(client, req.document_id))["approved_by"]
        assert (got["name"], got["key_sha256"]) == ("Dana Ruiz", dana.key_sha256)

    @pytest.mark.parametrize("how", ["drawn", "other-passkey", "no-pin", "other-name", "other-document"])
    async def test_nobody_and_nothing_else_can(self, http, tmp_path, how):  # noqa: F811
        client, _ = http
        key = new_key()
        await register(client, key)
        req = await _ask(client)
        await sign_request(client, req, **{
            "drawn": {}, "other-passkey": {"key": new_key()}, "no-pin": {"key": key, "flags": 0x01},
            "other-name": {"key": key, "name": "Mallory"}, "other-document": {"key": key, "signs": "ab" * 32},
        }[how])
        with pytest.raises(agent.NotApproved, match="without a signature from Dana"):
            await _fetch(client, req.document_id)
        assert not (tmp_path / "agent" / "signed").exists()

    @pytest.mark.parametrize("then", ["removed", "replaced"])
    async def test_losing_trust_voids_requests_already_sent(self, http, then):  # noqa: F811
        client, _ = http
        key = new_key()
        await register(client, key)
        req = await _ask(client)
        await sign_request(client, req, key)
        if then == "removed":
            approvers.remove_approver(DANA[1])
        else:
            await register(client, new_key())
        with pytest.raises(agent.NotApproved):
            await _fetch(client, req.document_id)

    async def test_refused_before_sending(self, http):  # noqa: F811
        client, _ = http
        with pytest.raises(agent.AssentError, match="not a registered approver"):
            await _ask(client)
        await register(client, new_key())
        with pytest.raises(agent.AssentError, match="won't work on"):
            await agent.request_signature(text="x", approver=DANA[1], base_url="https://etch.locker",
                                          api_url="http://testserver", client=client)


async def test_agents_can_see_approvers_but_not_add_them():
    mcp_mod = pytest.importorskip("etch.assent_mcp")
    tools = {t.name: t for t in await mcp_mod.server.list_tools()}
    assert set(tools) == {"request_signature", "list_approvers", "signature_status", "fetch_signed"}
    assert "approver" in tools["request_signature"].input_schema["properties"]


def test_command_line(tmp_path):
    def run(*args):
        return subprocess.run([sys.executable, "-m", "etch.enroll", *args], check=False, capture_output=True,
                              text=True, env={"ETCH_ASSENT_HOME": str(tmp_path), "PATH": ""})
    assert "No approvers yet" in run("list").stdout
    gone = run("remove", "x@example.com")
    assert gone.returncode == 1 and "not a registered approver" in gone.stderr and "Traceback" not in gone.stderr
