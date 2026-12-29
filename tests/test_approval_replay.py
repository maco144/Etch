"""The public replay page (site/approval): its browser checker must agree with examples/plc_approval/verify.py."""
from __future__ import annotations

import copy
import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

from examples.plc_approval.verify import verify

PAGE = Path(__file__).parents[1] / "site" / "approval"
EVIDENCE = json.loads((PAGE / "evidence.json").read_text())
ROOT = re.search(r'name="chain-root" content="([0-9a-f]{64})"', (PAGE / "index.html").read_text())[1]
CHANGE = next(iter(EVIDENCE["approvals"]))

RUN = """
import { verify, TAMPER } from %s;
import { readFileSync } from "node:fs";
const { cases, root, buttons } = JSON.parse(readFileSync(0));
const out = [];
for (const c of cases) { const r = await verify(c, root); if (!r.gatewaySignaturesChecked) throw new Error("no Ed25519"); out.push(r.problems); }
const page = {};
for (const how of buttons) page[how] = TAMPER[how](cases[0]);
console.log(JSON.stringify({ out, page }));
"""


CODE = json.loads((PAGE / "code" / "evidence.json").read_text())
CODE_ROOT = re.search(r'name="chain-root" content="([0-9a-f]{64})"', (PAGE / "code" / "index.html").read_text())[1]


def test_the_published_recording_verifies():
    result = verify(EVIDENCE, ROOT)
    assert result["ok"], result["problems"]
    assert (len(result["steps"]), len(result["approved_writes"]), len(result["unapproved_changes"])) == (10, 1, 0)


def _cases():
    def case(change):
        bad = copy.deepcopy(EVIDENCE)
        change(bad)
        return bad

    def files(e):
        return e["approvals"][CHANGE]

    def record(i, **edits):
        def change(e):
            entry = e["records"][i]
            entry["signed_json"] = json.dumps({**json.loads(entry["signed_json"]), **edits}, separators=(",", ":"))
        return change
    yield EVIDENCE
    for i in range(10):
        yield case(record(i, at="2020-01-01T00:00:00+00:00"))
        yield case(lambda e, i=i: e["records"].pop(i))
        yield case(lambda e, i=i: e["records"][i].update(signature=e["records"][i - 1]["signature"]))
        yield case(lambda e, i=i: e["records"][i]["proof"].update(timestamp=1.5))
    for field in ("signature", "statement", "client_data_json", "authenticator_data"):
        for junk in ("AAAA", None, "!!"):
            yield case(lambda e, f=field, j=junk: files(e)["approver_passkey"].update({f: j}))
    yield case(lambda e: files(e).update(approver_passkey=None))
    yield case(lambda e: files(e).update(signed_pdf=files(e)["sent_pdf"]))
    yield case(lambda e: files(e).update(sent_pdf=files(e)["signed_pdf"]))
    yield case(lambda e: files(e)["assent_proof"].update(payload_json='{"record_hash": "x"}'))
    yield case(lambda e: e["approvals"].clear())
    yield case(lambda e: e["records"].clear())
    yield case(lambda e: e["records"].append(e["records"][0]))


def test_the_published_code_recording_verifies():
    result = verify(CODE, CODE_ROOT)
    assert result["ok"], result["problems"]
    kinds = [json.loads(r["signed_json"])["kind"] for r in CODE["records"]]
    # The page's steps point at these positions.
    assert kinds == ["baseline", "approver_registered", "proposal", "approval_requested", "refused", "approved",
                     "written", "unapproved_change"]
    assert [r["how"] for r in result["releases"]] == ["baseline", "written", "unapproved_change"]
    assert {json.loads(r["signed_json"]).get("email") for r in CODE["records"]} == {None, "dana@example.com"}


def _code_cases():
    def case(change):
        bad = copy.deepcopy(CODE)
        change(bad)
        return bad

    def edit(i, **edits):
        def change(e):
            entry = e["records"][i]
            entry["signed_json"] = json.dumps({**json.loads(entry["signed_json"]), **edits}, separators=(",", ":"))
        return change
    yield CODE
    diff = json.loads(CODE["records"][2]["signed_json"])["diff"]
    for digest in CODE["programs"]:
        yield case(lambda e, d=digest: e["programs"].pop(d))
        yield case(lambda e, d=digest: e["programs"].update({d: "x"}))
    for i in range(8):
        yield case(lambda e, i=i: e["records"].pop(i))
    for i in (2, 6, 7):
        yield case(edit(i, diff=""))
        yield case(edit(i, diff=diff.replace("T#1200ms", "T#1300ms")))
        yield case(edit(i, diff="\n".join(line for line in diff.split("\n") if line[0] != "+")))
        yield case(edit(i, after_sha256=next(iter(CODE["programs"]))))
    yield case(lambda e: next(iter(e["approvals"].values())).update(approver_passkey=None))


def browser_verify(tmp_path, cases, root, buttons=()):
    """Run the page's checker in Node: {out: problems per case, page: each tampering button's file}."""
    script = tmp_path / "run.mjs"
    # A copy named .mjs, because Node treats a bare .js file as CommonJS.
    shutil.copy(PAGE / "verify.js", tmp_path / "verify.mjs")
    script.write_text(RUN % json.dumps("./verify.mjs"))
    run = subprocess.run(["node", script], input=json.dumps({"cases": cases, "root": root, "buttons": list(buttons)}),
                         capture_output=True, text=True, check=False)
    assert run.returncode == 0, run.stderr
    return json.loads(run.stdout)


@pytest.mark.parametrize(("cases", "root", "buttons"), [
    (_cases, ROOT, ["number", "signer", "remove"]), (_code_cases, CODE_ROOT, ["code", "signer", "remove"])],
    ids=["oven", "code"])
@pytest.mark.skipif(shutil.which("node") is None, reason="needs Node to run the page's checker")
def test_browser_checker_agrees_with_python(tmp_path, cases, root, buttons):
    cases = list(cases())
    got = browser_verify(tmp_path, cases, root, buttons)
    for case, theirs in zip(cases, got["out"], strict=True):
        assert theirs == verify(case, root)["problems"]
    assert got["out"][0] == [] and all(got["out"][1:])
    # Every button on the page that doctors the file must be caught, by Python too.
    assert not any(verify(doctored, root)["ok"] for doctored in got["page"].values())
