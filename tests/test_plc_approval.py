"""Tests for examples/plc_approval: nothing reaches the PLC without a signature, and the evidence can't be edited.

The signer here plays the browser at the protocol level, the same way test_assent_agent.py does.
"""
from __future__ import annotations

import asyncio
import copy
import hashlib
import json
import shutil
import subprocess
import sys
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest

from etch import assent_agent
from examples.approval import gateway as base
from examples.plc_approval import gateway as gw_mod
from examples.plc_approval import plc
from examples.plc_approval.verify import verify

from .test_approval_replay import browser_verify
from .test_approvers import new_key, sign_request, use_invite
from .test_assent_agent import http  # noqa: F401  (fixture: the real routers on an in-memory database)


@pytest.fixture
async def rig(http, tmp_path):  # noqa: F811
    from etch.auth import bootstrap_namespace
    client, _ = http
    _, key = await bootstrap_namespace("plant")
    oven = plc.OvenPLC(365.0)
    await oven.start()
    etch = httpx.AsyncClient(transport=client._transport, base_url="http://testserver",
                             headers={"Authorization": f"Bearer {key}"})
    gw = gw_mod.Gateway(oven.port, etch, client, "http://testserver", "http://testserver", tmp_path)
    await gw.start()
    yield gw, oven, client
    await oven.stop()
    await etch.aclose()


async def sign(client: httpx.AsyncClient, change: gw_mod.Change, *, signature: bool = True) -> None:
    url = urlsplit(change.request.sign_url)
    doc, frag = url.path.rsplit("/", 1)[-1], {k: v[0] for k, v in parse_qs(url.fragment).items()}
    key = assent_agent.b64url_decode(frag["key"])
    pdf = assent_agent.decrypt((await client.get(f"/v1/assent/document/{doc}")).content, key)
    before, after = hashlib.sha256(pdf).hexdigest(), hashlib.sha256(pdf + b"%signed").hexdigest()
    events = [("created", before), ("signed", before), ("finalized", after)]
    if not signature:
        events.pop(1)
    for i, (kind, digest) in enumerate(events, start=1):
        res = await client.post("/v1/assent/stamp", json={
            "document_id": doc, "event_type": kind, "document_hash": digest, "parent_hash": before, "event_index": i,
            "signer": {"method": "drawn", "name": "Dana Ruiz"} if kind == "signed" else None})
        assert res.status_code == 200, res.text
    res = await client.put(f"/v1/assent/document/{doc}", content=assent_agent.encrypt(pdf + b"%signed", key),
                           headers={"X-Assent-Write-Token": frag["wt"], "Content-Type": "application/octet-stream"})
    assert res.status_code == 204, res.text


def kinds(gw) -> list[str]:
    return [json.loads(r["signed_json"])["kind"] for r in gw.records]


async def approved_change(rig):
    gw, oven, client = rig
    change = await gw.propose(378.0, "under-cured")
    await sign(client, change)
    await gw.poll_approval()
    return gw, oven, change


async def test_a_signed_change_is_written_and_verifies(rig, tmp_path):
    gw, oven, change = await approved_change(rig)
    assert (change.state, oven.setpoint) == ("written", 3780)
    assert kinds(gw) == ["baseline", "proposal", "approval_requested", "approved", "written"]
    result = verify(gw.evidence(), gw.root)
    assert result["ok"], result["problems"]
    assert len(result["approved_writes"]) == 1

    # The checker runs as a lone file, isolated from this repo.
    path = tmp_path / "evidence.json"
    path.write_text(json.dumps(gw.evidence()))
    script = Path(gw_mod.__file__).with_name("verify.py")

    def check(root):
        return subprocess.run([sys.executable, "-I", script, path, "--root", root],
                              check=False, capture_output=True, text=True)

    run = await asyncio.to_thread(check, gw.root)
    assert run.returncode == 0 and "365 -> 378 F" in run.stdout, run.stdout + run.stderr
    assert (await asyncio.to_thread(check, "0" * 64)).returncode == 1


async def test_nothing_is_written_before_a_signature(rig):
    gw, oven, _ = rig
    change = await gw.propose(378.0, "under-cured")
    await gw.poll_approval()
    with pytest.raises(gw_mod.Refused):
        await gw.write_without_approval()
    assert (change.state, oven.setpoint, kinds(gw)[-1]) == ("waiting", 3650, "refused")


async def test_finalizing_without_signing_is_not_approval(rig):
    gw, oven, client = rig
    change = await gw.propose(378.0, "under-cured")
    await sign(client, change, signature=False)
    await gw.poll_approval()
    assert (change.state, oven.setpoint) == ("refused", 3650)


async def test_out_of_range_never_reaches_a_person(rig):
    gw, oven, _ = rig
    with pytest.raises(gw_mod.Refused):
        await gw.propose(450.0, "hotter")
    assert (gw.changes[-1].request, oven.setpoint) == (None, 3650)
    assert kinds(gw)[-1] == "refused"


@pytest.mark.parametrize("how", ["reject", "expire"])
async def test_a_signature_that_comes_too_late_does_nothing(rig, monkeypatch, how):
    gw, oven, client = rig
    change = await gw.propose(378.0, "under-cured")
    if how == "reject":
        await gw.reject()
    else:
        monkeypatch.setattr(base, "APPROVAL_WINDOW_S", -1)
    await sign(client, change)
    await gw.poll_approval()
    assert oven.setpoint == 3650
    assert change.state == ("rejected" if how == "reject" else "expired")


async def test_no_evidence_no_write(rig, monkeypatch):
    gw, oven, client = rig
    await sign(client, await gw.propose(378.0, "under-cured"))
    real = gw._commit

    async def failing(kind, *args):
        if kind == "approved":
            raise httpx.ConnectError("Etch is down")
        return await real(kind, *args)

    monkeypatch.setattr(gw, "_commit", failing)
    await gw.poll_approval()
    assert (gw.changes[-1].state, oven.setpoint) == ("refused", 3650)


async def test_a_change_at_the_panel_is_recorded_and_voids_the_pending_approval(rig):
    gw, oven, client = rig
    change = await gw.propose(378.0, "under-cured")
    await plc.write_setpoint(oven.port, 371.0)
    await sign(client, change)
    await gw.poll_approval()
    assert (change.state, oven.setpoint) == ("refused", 3710)
    result = verify(gw.evidence(), gw.root)
    assert result["ok"], result["problems"]
    assert [u["after"] for u in result["unapproved_changes"]] == [371.0]
    assert result["approved_writes"] == []


async def _registered(rig, key):
    gw, _, client = rig
    await gw.invite_approver("Dana Ruiz", "dana@example.com")
    await gw.poll_invite()
    assert gw.invite["used"] is False
    code = await use_invite(client, gw.invite["url"], key, origin="http://testserver")
    await gw.poll_invite()
    assert gw.invite["used"] is True
    await gw.confirm_approver(code)


async def test_a_registered_approver_is_the_only_one_who_can_move_the_oven(rig):
    gw, oven, client = rig
    key = new_key()
    await _registered(rig, key)

    thief = await gw.propose(378.0, "under-cured")
    await sign(client, thief)  # has the link, types "Dana Ruiz", draws a signature
    await gw.poll_approval()
    assert (thief.state, oven.setpoint, kinds(gw)[-1]) == ("refused", 3650, "refused")

    change = await gw.propose(378.0, "under-cured")
    await sign_request(client, change.request, key, origin="http://testserver")
    await gw.poll_approval()
    assert (change.state, oven.setpoint, change.signer["name"]) == ("written", 3780, "Dana Ruiz")
    good = gw.evidence()
    result = verify(good, gw.root)
    assert result["ok"], result["problems"]

    want = "it was not signed with Dana Ruiz's registered passkey"
    for swap in (None, {}, {**good["approvals"][change.id]["approver_passkey"], "signature": "AAAA"}):
        bad = copy.deepcopy(good)
        bad["approvals"][change.id]["approver_passkey"] = swap
        assert any(want in p for p in verify(bad, gw.root)["problems"])


async def test_a_passkey_statement_must_name_the_email_hash_on_the_approvers_event(rig, tmp_path):
    """A /2 statement names an email_hash nobody outside Etch can recompute: it must be the one Assent recorded."""
    import base64
    gw, _, client = rig
    key = new_key()
    await _registered(rig, key)
    change = await gw.propose(378.0, "under-cured")
    await sign_request(client, change.request, key, origin="http://testserver")
    await gw.poll_approval()
    good = gw.evidence()
    statement = json.loads(good["approvals"][change.id]["approver_passkey"]["statement"])
    i, approved = next((i, json.loads(r["signed_json"])) for i, r in enumerate(good["records"])
                       if json.loads(r["signed_json"])["kind"] == "approved")
    assert statement["type"] == "etch-assent-passkey/2"
    assert approved["signer"]["email_hash"] == statement["email_hash"]
    assert verify(good, gw.root)["ok"]

    # Even the gateway's key holder, rebuilding a consistent chain, can't make it vouch for another email hash.
    bad = copy.deepcopy(good)
    _edit(bad["records"][i], signer={**approved["signer"], "email_hash": "0" * 64})
    bad["records"][i]["signature"] = base64.b64encode(
        gw.gateway_key.sign(bad["records"][i]["signed_json"].encode())).decode()
    _rechain(bad)
    want = [f"record {i + 1} (written): it was not signed with Dana Ruiz's registered passkey"]
    assert verify(bad)["problems"] == want
    if shutil.which("node"):  # the replay page's checker must agree
        assert browser_verify(tmp_path, [good, bad], None)["out"] == [[], want]


def _edit(entry, **changes):
    entry["signed_json"] = json.dumps({**json.loads(entry["signed_json"]), **changes},
                                      sort_keys=True, separators=(",", ":"))


def _rechain(evidence):
    """What an insider with the chain but not the keys can do: recompute every hash after an edit."""
    def sha(text):
        return hashlib.sha256(text.encode()).hexdigest()
    prev = "0" * 64
    for entry in evidence["records"]:
        p = entry["proof"]
        p["payload_json"] = json.dumps({**json.loads(p["payload_json"]), "record_hash": sha(entry["signed_json"])})
        p["prev_root"], p["payload_hash"] = prev, sha(p["payload_json"])
        p["leaf_hash"] = sha(f"{prev}:record_commit:{p['payload_hash']}:{p['timestamp']}")
        prev = p["mmr_root"] = sha(f"{prev}:{p['leaf_hash']}")


async def test_every_kind_of_tampering_is_caught(rig):
    gw, _, change = await approved_change(rig)
    good, root = gw.evidence(), gw.root

    def broken(mutate, root=root):
        bad = copy.deepcopy(good)
        mutate(bad)
        return not verify(bad, root)["ok"]

    assert broken(lambda e: _edit(e["records"][-1], after=371.0))
    assert broken(lambda e: _edit(e["records"][3], signer={"name": "Someone Else"}))
    assert broken(lambda e: e["records"].pop(2))
    assert broken(lambda e: e["records"].pop())  # cut short: only the root shows it
    assert not broken(lambda e: e["records"].pop(), root=None)
    assert broken(lambda e: e["approvals"].clear())
    assert broken(lambda e: e["approvals"][change.id].update(signed_pdf="JVBERi0="))

    def edit_and_rechain(e):
        _edit(e["records"][-1], after=371.0)
        _rechain(e)
    # Even with the gateway's keys, a log can't be made to start over so that a change goes missing.
    def start_over(e):
        e["records"].append(copy.deepcopy(e["records"][0]))
        _rechain(e)
    assert broken(start_over, root=None)
    assert broken(edit_and_rechain, root=None)  # hashes agree again; the gateway's signature does not


async def test_even_the_key_holder_cannot_swap_what_was_signed_for(rig):
    """An insider with the gateway's keys can rebuild a consistent chain, but not the signed document."""
    import base64
    gw, _, _ = await approved_change(rig)
    e = copy.deepcopy(gw.evidence())
    _edit(e["records"][1], reason="a better-sounding reason")
    e["records"][1]["signature"] = base64.b64encode(gw.agent_key.sign(e["records"][1]["signed_json"].encode())).decode()
    digest = hashlib.sha256(e["records"][1]["signed_json"].encode()).hexdigest()
    for i in (2, 3):
        _edit(e["records"][i], proposal_sha256=digest)
        e["records"][i]["signature"] = base64.b64encode(
            gw.gateway_key.sign(e["records"][i]["signed_json"].encode())).decode()
    _rechain(e)
    problems = verify(e)["problems"]
    assert problems == ["record 4 (written): the document sent for signature does not name this proposal"]


async def test_plc_rejects_what_it_should(rig):
    _, oven, _ = rig
    with pytest.raises(plc.ModbusError):
        await plc._request(oven.port, b"\x06\x00\x01\x0e\x42")  # register 1 is the thermometer
    with pytest.raises(plc.ModbusError):
        await plc._request(oven.port, b"\x03\x00\x00\x00\x09")
