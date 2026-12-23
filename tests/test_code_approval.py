"""Tests for examples/code_approval: main moves only to a commit a person signed for, and the evidence shows who."""
from __future__ import annotations

import asyncio
import base64
import copy
import hashlib
import json
import subprocess
import sys

import httpx
import pytest

from etch import assent_docs_api
from examples.approval import gateway as base
from examples.code_approval import gateway as gw_mod
from examples.code_approval.repo import PROGRAM, GitError, Repo, _git
from examples.code_approval.server import QUICK_FIX, START, CodeDemo
from examples.plc_approval import verify as checker
from examples.plc_approval.verify import verify, who_approved

from .test_approvers import new_key, sign_request, use_invite
from .test_assent_agent import http  # noqa: F401  (fixture: the real routers on an in-memory database)
from .test_plc_approval import _edit, _rechain, kinds, sign

LONGER = START.replace("T#800ms", "T#1200ms")


@pytest.fixture
async def rig(http, tmp_path):  # noqa: F811
    from etch.auth import bootstrap_namespace
    client, _ = http
    _, key = await bootstrap_namespace("plant")
    etch = httpx.AsyncClient(transport=client._transport, base_url="http://testserver",
                             headers={"Authorization": f"Bearer {key}"})
    gw = gw_mod.Gateway(Repo.create(tmp_path, START), etch, client, "http://testserver", "http://testserver", tmp_path)
    await gw.start()
    yield gw, client
    await etch.aclose()


async def propose(gw, program=LONGER):
    return await gw.propose(await gw.target.agent_branch(program, "Longer cases"), "longer cases")


async def released(rig):
    gw, client = rig
    change = await propose(gw)
    await sign(client, change)
    await gw.poll_approval()
    assert change.state == "written", change.note
    return gw, change


async def test_a_signed_change_is_released_and_anyone_can_ask_who_approved_it(rig, tmp_path):
    gw, change = await released(rig)
    assert await gw.target.head() == change.after
    assert await gw.target.program(change.after) == LONGER
    assert kinds(gw) == ["baseline", "proposal", "approval_requested", "approved", "written"]
    assert b"T#1200ms" in change.sent_pdf and b"T#800ms" in change.sent_pdf  # the person saw both lines

    evidence, program = tmp_path / "evidence.json", tmp_path / PROGRAM
    evidence.write_text(json.dumps(gw.evidence()))

    def check(text):
        program.write_text(text)
        return subprocess.run([sys.executable, "-I", checker.__file__, evidence, "--root", gw.root, "--program", program],
                              check=False, capture_output=True, text=True)

    run = await asyncio.to_thread(check, LONGER)
    assert run.returncode == 0 and "the current version. Approved by someone who gave the name Dana Ruiz" in run.stdout
    run = await asyncio.to_thread(check, START)
    assert run.returncode == 0 and "already live when the log started" in run.stdout
    run = await asyncio.to_thread(check, LONGER.replace("1200", "1300"))
    assert run.returncode == 1 and "never a released version" in run.stdout


async def test_git_itself_turns_away_an_unsigned_push(rig):
    gw, _ = rig
    before = await gw.target.head()
    change = await propose(gw)
    with pytest.raises(GitError, match="only moves when a person signs"):
        await gw.target.agent_push_to_main(change.after)
    with pytest.raises(gw_mod.Refused):
        await CodeDemo().jump(gw)
    assert (await gw.target.head(), kinds(gw)[-1], change.state) == (before, "refused", "waiting")


def _agent_commit(repo, *, files=(), mode=None, parent=None):
    """A commit the gateway should not put in front of a person."""
    _git(repo.agent, "fetch", "-q", "origin", "main")
    _git(repo.agent, "checkout", "-q", "--detach", parent or "FETCH_HEAD")
    (repo.agent / PROGRAM).write_text(LONGER)
    for name in files:
        (repo.agent / name).write_text("extra")
    if mode:
        (repo.agent / PROGRAM).chmod(mode)
    _git(repo.agent, "add", "-A")
    _git(repo.agent, "commit", "-q", "-m", "Longer cases")
    commit = _git(repo.agent, "rev-parse", "HEAD").strip()
    _git(repo.agent, "push", "-q", "origin", f"HEAD:refs/heads/agent/{commit[:10]}")
    return commit


@pytest.mark.parametrize("trick", ["second file", "file mode", "old base", "two commits", "hidden characters", "no change"])
async def test_what_the_document_could_not_show_is_never_sent_out(rig, trick):
    gw, _ = rig
    repo, first = gw.target, await gw.target.head()
    if trick == "second file":
        commit = _agent_commit(repo, files=["SafetyStop.st"])
    elif trick == "file mode":
        commit = _agent_commit(repo, mode=0o755)
    elif trick == "old base":
        await repo.edit_on_server(START.replace(*QUICK_FIX))
        commit = _agent_commit(repo, parent=first)
    elif trick == "two commits":
        _agent_commit(repo)
        commit = _agent_commit(repo, files=["x"], parent="HEAD")
    elif trick == "hidden characters":
        commit = await repo.agent_branch(LONGER.replace("Jammed;", "Jammed;\u202e"), "Longer cases")
    else:
        commit = first
    live = await repo.head()
    with pytest.raises(gw_mod.Refused):
        await gw.propose(commit, "longer cases")
    assert gw.changes[-1].request is None
    assert await repo.head() == live
    result = verify(gw.evidence(), gw.root)
    assert result["ok"], result["problems"]


async def test_an_edit_on_the_server_is_recorded_and_voids_the_pending_approval(rig):
    gw, client = rig
    change = await propose(gw)
    fixed = START.replace(*QUICK_FIX)
    commit = await gw.target.edit_on_server(fixed)
    await sign(client, change)
    await gw.poll_approval()
    assert (change.state, await gw.target.head()) == ("refused", commit)
    result = verify(gw.evidence(), gw.root)
    assert result["ok"], result["problems"]
    assert [u["after"] for u in result["unapproved_changes"]] == [commit]
    approved, answer = who_approved(result["releases"], fixed.encode())
    assert not approved and "NOBODY APPROVED IT" in answer


async def test_losing_a_race_for_main_releases_nothing(rig, monkeypatch):
    """main moves after the last check and before the release: git's compare-and-swap has to catch it."""
    gw, client = rig
    change = await propose(gw)
    await sign(client, change)
    real, fixed = gw.target.release, START.replace(*QUICK_FIX)

    async def raced(before, after):
        await gw.target.edit_on_server(fixed)
        await real(before, after)

    monkeypatch.setattr(gw.target, "release", raced)
    await gw.poll_approval()
    assert change.state == "refused"
    assert await gw.target.program(await gw.target.head()) == fixed
    await gw.watch()
    result = verify(gw.evidence(), gw.root)
    assert result["ok"], result["problems"]
    assert (len(result["approved_writes"]), len(result["unapproved_changes"])) == (0, 1)


async def test_a_late_signature_releases_nothing(rig, monkeypatch):
    gw, client = rig
    before, change = await gw.target.head(), await propose(gw)
    monkeypatch.setattr(base, "APPROVAL_WINDOW_S", -1)
    await sign(client, change)
    await gw.poll_approval()
    assert (change.state, await gw.target.head()) == ("expired", before)


async def test_only_the_registered_approver_can_release(rig):
    gw, client = rig
    key, before = new_key(), await gw.target.head()
    await gw.invite_approver("Dana Ruiz", "dana@example.com")
    code = await use_invite(client, gw.invite["url"], key, origin="http://testserver")
    await gw.poll_invite()
    await gw.confirm_approver(code)

    thief = await propose(gw)
    await sign(client, thief)  # types "Dana Ruiz" and draws a signature
    await gw.poll_approval()
    assert (thief.state, await gw.target.head()) == ("refused", before)

    change = await propose(gw)
    await sign_request(client, change.request, key, origin="http://testserver")
    await gw.poll_approval()
    assert change.state == "written", change.note
    result = verify(gw.evidence(), gw.root)
    assert result["ok"], result["problems"]
    assert "Approved by Dana Ruiz's registered passkey" in who_approved(result["releases"], LONGER.encode())[1]


async def test_tampering_with_the_code_is_caught(rig):
    gw, _ = await released(rig)
    good, root = gw.evidence(), gw.root
    new = hashlib.sha256(LONGER.encode()).hexdigest()

    def problems(mutate, root=root):
        bad = copy.deepcopy(good)
        mutate(bad)
        return verify(bad, root)["problems"]

    assert verify(good, root)["ok"]
    assert any("text was altered" in p for p in problems(lambda e: e["programs"].update({new: START})))
    assert any("text is missing" in p for p in problems(lambda e: e["programs"].pop(new)))
    assert problems(lambda e: e["records"].pop())
    assert problems(lambda e: CodeDemo().tamper(e))

    # An insider with every gateway key still can't make the record show other lines than the ones that changed...
    def forge(e, i, **changes):
        _edit(e["records"][i], **changes)
        key = gw.agent_key if i == 1 else gw.gateway_key
        e["records"][i]["signature"] = base64.b64encode(key.sign(e["records"][i]["signed_json"].encode())).decode()

    def other_lines(e):
        forge(e, 1, diff="--- before\n+++ after\n@@ -1 +1 @@\n-a\n+b")
        _rechain(e)
    assert any("lines shown for approval" in p for p in problems(other_lines, None))

    # ...or release a different program under the same approval.
    def other_program(e):
        text = LONGER.replace(*QUICK_FIX)
        digest = hashlib.sha256(text.encode()).hexdigest()
        e["programs"][digest] = text
        forge(e, 4, after_sha256=digest, diff=checker.program_diff(START, text))
        _rechain(e)
    assert problems(other_program, None) == [
        "record 4 (written): the program released is not the program that was approved"]


async def test_the_agent_never_runs_out_of_script(rig):
    gw, client = rig
    demo = CodeDemo()
    for turn in range(7):
        assent_docs_api._upload_limiter.reset()  # the public server's hourly cap
        await demo.propose(gw)
        change = gw.changes[-1]
        await sign(client, change)
        await gw.poll_approval()
        assert change.state == "written", (turn, change.note)
        if turn == 3:
            await demo.bypass(gw)
    assert verify(gw.evidence(), gw.root)["ok"]
