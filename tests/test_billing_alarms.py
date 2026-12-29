"""deploy/etch-billing-alarms.sh with `etch-billing alarms`: each saved alarm reaches alert_send once, and a check
that can't run alarms. The fake docker runs the real command against a database file of the test's own."""
from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

SCRIPT = Path(__file__).parent.parent / "deploy" / "etch-billing-alarms.sh"

RAISE = """
import asyncio, sys
from etch import billing
from etch.db import create_tables
async def go():
    await create_tables()
    for key in sys.argv[1:]:
        await billing._alarm("ns_a", {}, key, "%s: payment %s\\tis odd\\nrefund it", "ns_a", key)
asyncio.run(go())
"""


@pytest.fixture
def run(tmp_path):
    sent, calls = tmp_path / "sent", tmp_path / "calls"
    bin_ = tmp_path / "bin"
    bin_.mkdir()
    # docker compose exec -T etch CMD ARGS...: CMD (installed with etch) runs here, unless the container is "down".
    (bin_ / "docker").write_text(
        f'#!/bin/bash\necho "$*" >> {calls}\n'
        f'[ -e {tmp_path}/container-down ] && {{ echo "service \\"etch\\" is not running" >&2; exit 1; }}\n'
        f'[ -e {tmp_path}/mark-down ] && [[ "$*" == *--sent* ]] && exit 1\n'
        f'exec {Path(sys.executable).parent}/"$5" "${{@:6}}"\n')
    (bin_ / "docker").chmod(0o755)
    lib = tmp_path / "alert.sh"
    lib.write_text(f'alert_send() {{ [ -e {tmp_path}/down ] && return 1; printf "%s\\n%s\\n--\\n" "$1" "$2" >> {sent}; }}\n')
    env = {**os.environ, "PATH": f"{bin_}:{os.environ['PATH']}", "ETCH_ALERT_LIB": str(lib),
           "ETCH_ALARM_STATE": str(tmp_path / "state"),
           "ETCH_DATABASE_URL": f"sqlite+aiosqlite:///{tmp_path / 'etch.db'}"}

    def go(*keys: str) -> tuple[int, str]:
        if keys:   # raised by the app, as many times as it likes
            subprocess.run([sys.executable, "-c", RAISE, *keys], check=True, env=env, cwd=tmp_path)
        code = subprocess.run([SCRIPT], check=False, env=env, cwd=tmp_path, capture_output=True).returncode
        return code, sent.read_text() if sent.exists() else ""

    go.calls, go.tmp = calls, tmp_path
    return go


def test_each_alarm_is_sent_once(run):
    code, sent = run("p1")
    assert code == 0 and sent.count("Etch Billing ALARM") == 1
    assert "ns_a: payment p1 is odd refund it\n\nRaised: 20" in sent   # one line, whatever the message holds
    code, sent = run("p1", "p2")                                         # p1 raised again: already saved
    assert code == 0 and sent.count("Etch Billing ALARM") == 2 and "payment p2" in sent
    assert run() == (0, sent)                                            # and never again
    assert run.calls.read_text().count("--sent") == 2


def test_an_alarm_that_could_not_be_sent_is_sent_next_time(run):
    (run.tmp / "down").touch()
    assert run("p1") == (1, "")
    (run.tmp / "down").unlink()
    code, sent = run()
    assert code == 0 and sent.count("Etch Billing ALARM") == 1


def test_alarms_raised_while_the_container_is_down_are_sent_when_it_is_back(run):
    run("p0")
    (run.tmp / "container-down").touch()
    code, sent = run()
    assert code == 1 and sent.count("check FAILED") == 1 and "is not running" in sent
    assert run() == (1, sent)                                   # once, not every 5 minutes
    (run.tmp / "container-down").unlink()
    run("p1")                                                   # what the database kept, the log would have lost
    code, sent = run()
    assert code == 0 and sent.count("Etch Billing ALARM") == 2 and "payment p1" in sent
    (run.tmp / "container-down").touch()
    assert run()[1].count("check FAILED") == 2                  # a new outage is news again


def test_an_alarm_sent_but_not_marked_is_not_sent_again(run):
    (run.tmp / "mark-down").touch()
    code, sent = run("p1")
    assert code == 1 and sent.count("Etch Billing ALARM") == 1 and sent.count("check FAILED") == 1
    run("p2")
    code, sent = run()
    assert code == 1 and sent.count("Etch Billing ALARM") == 2 and "payment p2" in sent   # p1 not again
    (run.tmp / "mark-down").unlink()
    assert run() == (0, sent)                                   # both marked now, and nothing repeats
    assert run() == (0, sent)


def test_an_alert_send_that_reads_stdin_does_not_eat_the_list(run, tmp_path):
    lib = tmp_path / "alert.sh"
    lib.write_text(lib.read_text().replace("{ ", "{ cat >/dev/null; ", 1))
    code, sent = run("p1", "p2", "p3")
    assert code == 0 and sent.count("Etch Billing ALARM") == 3


def test_without_the_alert_library_it_fails_loudly(run, tmp_path):
    (tmp_path / "alert.sh").write_text("")
    assert run("p1")[0] == 1
    assert not run.calls.exists()                               # nothing read, so nothing marked sent
