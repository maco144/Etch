"""The portable approval receipt: export once over the network, verify with networking off."""
from __future__ import annotations

import base64
import copy
import hashlib
import json
import socket
import stat

import pytest
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat

from etch import assent_agent as agent
from etch import receipt as receipt_mod

from .test_approvers import _ask, new_key, register, sign_request
from .test_assent_agent import http  # noqa: F401


async def _export(client, req, path):
    return await receipt_mod.export_receipt(req.document_id, path, api_url="http://testserver", client=client)


@pytest.fixture
async def exported(http, tmp_path):  # noqa: F811
    client, _ = http
    key = new_key()
    await register(client, key)
    req = await _ask(client)
    await sign_request(client, req, key)
    path = tmp_path / "out" / "receipt.json"
    result = await _export(client, req, path)
    return result, json.loads(path.read_text()), path


@pytest.fixture
def offline(monkeypatch):
    def refuse(*args, **kwargs):
        raise OSError("networking is off in this test")
    monkeypatch.setattr(socket, "socket", refuse)
    monkeypatch.setattr(socket, "create_connection", refuse)


class TestExport:
    async def test_writes_a_private_file_that_checks_out(self, exported):
        result, data, path = exported
        assert result["ok"] and result["approver"]["name"] == "Dana Ruiz"
        assert stat.S_IMODE(path.stat().st_mode) == 0o600
        assert data["format"] == receipt_mod.FORMAT
        assert [e["event"]["event_type"] for e in data["events"]] == ["uploaded", "created", "signed", "finalized"]
        assert "public_key" in data["approver"] and "signed_pdf" in data

    async def test_never_overwrites(self, http, exported):  # noqa: F811
        client, _ = http
        _, data, path = exported
        req = agent.load_request(data["document_id"])
        with pytest.raises(agent.AssentError, match="already exists"):
            await _export(client, req, path)

    async def test_refused_when_someone_else_signed(self, http, tmp_path):  # noqa: F811
        client, _ = http
        await register(client, new_key())
        req = await _ask(client)
        await sign_request(client, req, new_key())
        with pytest.raises(agent.NotApproved):
            await _export(client, req, tmp_path / "r.json")
        assert not (tmp_path / "r.json").exists()

    async def test_refused_without_an_approver(self, http, tmp_path):  # noqa: F811
        client, _ = http
        req = await agent.request_signature(text="x", base_url="https://assent.to", api_url="http://testserver",
                                            client=client)
        with pytest.raises(agent.AssentError, match="named no approver"):
            await _export(client, req, tmp_path / "r.json")


def _other_key():
    spki = new_key().public_key().public_bytes(Encoding.DER, PublicFormat.SubjectPublicKeyInfo)
    return base64.b64encode(spki).decode(), hashlib.sha256(spki).hexdigest()


def _signed(data):
    return next(e["event"] for e in data["events"] if e["event"]["event_type"] == "signed")


def change_pdf(data):
    data["signed_pdf"] = base64.b64encode(base64.b64decode(data["signed_pdf"]) + b" ").decode()


def other_passkey(data):
    data["approver"]["public_key"], data["approver"]["key_sha256"] = _other_key()


def edit_event(data):
    _signed(data)["signer"]["name"] = "Mallory"
    data["approver"]["name"] = "Mallory"


def edit_committed_event(data):
    proof = next(e["proof"] for e in data["events"] if e["event"]["event_type"] == "signed")
    proof["event_json"] = proof["event_json"].replace("Dana Ruiz", "Mallory")


def drop_event(data):
    del data["events"][1]


class TestVerify:
    async def test_passes_offline(self, exported, offline, capsys):
        _, _, path = exported
        assert receipt_mod.main(["verify", str(path)]) == 0
        out = capsys.readouterr().out
        assert out.startswith("OK:") and "Dana Ruiz" in out
        assert "saved separately" in out and "enrollment code" in out

    @pytest.mark.parametrize("tamper, why", [
        (change_pdf, "signed PDF is not the finalized document"),
        (other_passkey, "no event is signed with Dana Ruiz's passkey"),
        (edit_event, "not the event the chain committed to"),
        (edit_committed_event, "not the event the chain committed to"),
        (drop_event, "out of order"),
    ], ids=["changed-pdf", "other-passkey", "edited-event", "edited-committed-event", "dropped-event"])
    async def test_tampering_fails(self, exported, offline, tmp_path, capsys, tamper, why):
        _, data, _ = exported
        bad = copy.deepcopy(data)
        tamper(bad)
        result = receipt_mod.verify_receipt(bad)
        assert not result["ok"]
        assert any(why in p for p in result["problems"]), result["problems"]
        path = tmp_path / "bad.json"
        path.write_text(json.dumps(bad))
        assert receipt_mod.main(["verify", str(path)]) == 1
        assert "FAILED" in capsys.readouterr().out

    async def test_saved_root(self, exported, offline, capsys):
        _, data, path = exported
        root = data["events"][-1]["proof"]["mmr_root"]
        assert receipt_mod.verify_receipt(data, root)["root_event"] == 3
        assert receipt_mod.main(["verify", str(path), "--root", root]) == 0
        assert "after event 3" in capsys.readouterr().out
        assert not receipt_mod.verify_receipt(data, "ab" * 32)["ok"]

    def test_garbage_is_a_failure_not_a_crash(self, tmp_path, capsys):
        assert not receipt_mod.verify_receipt({"format": receipt_mod.FORMAT})["ok"]
        assert not receipt_mod.verify_receipt({"format": "other"})["ok"]
        path = tmp_path / "x.json"
        path.write_text("not json")
        assert receipt_mod.main(["verify", str(path)]) == 1
