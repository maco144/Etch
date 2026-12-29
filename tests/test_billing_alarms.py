"""deploy/etch-billing-alarms.sh: each Billing ALARM line reaches alert_send once, and a log it can't read alarms."""
from __future__ import annotations

import logging
import os
import subprocess
from pathlib import Path

import pytest

from etch import server

SCRIPT = Path(__file__).parent.parent / "deploy" / "etch-billing-alarms.sh"


def _line(text: str, level: str = "CRITICAL", name: str = "etch.billing", ts: str = "2026-12-28T10:00:00.1Z") -> str:
    """A line as `docker compose logs --timestamps` prints it, in the format server.configure_logging sets."""
    record = logging.LogRecord(name, getattr(logging, level), "", 0, text, None, None)
    return f"{ts} {logging.Formatter(server.LOG_FORMAT).format(record)}"


@pytest.fixture
def run(tmp_path):
    log, sent, calls = tmp_path / "log", tmp_path / "sent", tmp_path / "calls"
    bin_ = tmp_path / "bin"
    bin_.mkdir()
    (bin_ / "docker").write_text(f'#!/bin/bash\necho "$*" >> {calls}\n[ -e {log} ] || {{ echo "no such service" >&2; exit 1; }}\ncat {log}\n')
    (bin_ / "docker").chmod(0o755)
    lib = tmp_path / "alert.sh"
    lib.write_text(f'alert_send() {{ [ -e {tmp_path}/down ] && return 1; printf "%s\\n%s\\n--\\n" "$1" "$2" >> {sent}; }}\n')
    env = {**os.environ, "PATH": f"{bin_}:{os.environ['PATH']}", "ETCH_ALERT_LIB": str(lib),
           "ETCH_ALARM_STATE": str(tmp_path / "state")}

    def go(*lines: str) -> tuple[int, str]:
        if lines:
            log.write_text("".join(f"{x}\n" for x in lines))
        code = subprocess.run([SCRIPT], check=False, env=env, cwd=tmp_path, capture_output=True).returncode
        return code, sent.read_text() if sent.exists() else ""

    go.log, go.calls, go.tmp = log, calls, tmp_path
    return go


def test_each_alarm_is_sent_once(run):
    one = _line("Billing ALARM: ns_a: chargeback d1 on payment p1 (FRAUD)")
    noise = [_line("Billing ALARM: not ours", name="etch.api"), _line("Billing ALARM: info", level="INFO"),
             _line("sync ns_a", level="INFO")]
    code, sent = run(one, *noise)
    assert code == 0 and sent.count("Etch Billing ALARM") == 1
    assert "ns_a: chargeback d1 on payment p1 (FRAUD)" in sent and "not ours" not in sent and "info" not in sent
    two = _line("Billing ALARM: ns_b: payment p2 has no subscription", ts="2026-12-28T10:05:00.1Z")
    code, sent = run(one, *noise, two)
    assert code == 0 and sent.count("Etch Billing ALARM") == 2 and "ns_b" in sent
    assert run()[1] == sent                                     # and never again
    reads = run.calls.read_text().splitlines()
    assert "--since" not in reads[0] and all("--since" in r for r in reads[1:])


def test_an_alarm_that_could_not_be_sent_is_sent_next_time(run):
    (run.tmp / "down").touch()
    assert run(_line("Billing ALARM: ns_a: x")) == (1, "")
    (run.tmp / "down").unlink()
    code, sent = run()
    assert code == 0 and sent.count("Etch Billing ALARM") == 1
    assert "--since" not in run.calls.read_text().splitlines()[-1]   # read again from where the failed run did


def test_a_log_it_cannot_read_alarms_once(run):
    code, sent = run()
    assert code == 1 and sent.count("can't read the log") == 1 and "no such service" in sent
    assert run() == (1, sent)                                   # once, not every 5 minutes
    run.log.write_text("")
    assert run()[0] == 0
    run.log.unlink()
    assert run()[1].count("can't read the log") == 2           # a new outage is news again


def test_without_the_alert_library_it_fails_loudly(run, tmp_path):
    (tmp_path / "alert.sh").write_text("")
    assert run(_line("Billing ALARM: ns_a: x"))[0] == 1
    assert not (tmp_path / "state" / "last").exists()             # nothing counted as sent
