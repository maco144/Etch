"""deploy/etch-backup.sh against a real Postgres of the test's own: a good night leaves an offsite copy that decrypts
and restores with every row, and last-good moves; a night that fails says why and leaves last-good where it was."""
from __future__ import annotations

import glob
import os
import shutil
import subprocess
import time
from pathlib import Path

import pytest

SCRIPT = Path(__file__).parent.parent / "deploy" / "etch-backup.sh"
PG_BIN = next((os.path.dirname(p) for p in [shutil.which("initdb"), *sorted(glob.glob("/usr/lib/postgresql/*/bin/initdb"))]
               if p), None)
pytestmark = pytest.mark.skipif(not (PG_BIN and shutil.which("gpg")), reason="needs Postgres server binaries and gpg")


@pytest.fixture
def pg(tmp_path):
    data, sock = tmp_path / "pg", tmp_path / "sock"
    sock.mkdir()
    subprocess.run([f"{PG_BIN}/initdb", "-D", data, "-U", "etch", "--auth=trust"], check=True, capture_output=True)
    subprocess.run([f"{PG_BIN}/pg_ctl", "-D", data, "-w", "-l", tmp_path / "pg.log", "-o",
                    f"-c listen_addresses='' -c unix_socket_directories={sock} -c fsync=off", "start"],
                   check=True, capture_output=True)
    env = {**os.environ, "PATH": f"{PG_BIN}:{os.environ['PATH']}", "PGHOST": str(sock), "PGUSER": "etch"}

    def sql(db: str, q: str) -> str:
        return subprocess.run(["psql", "-d", db, "-v", "ON_ERROR_STOP=1", "-Atc", q], env=env, check=True,
                              capture_output=True, text=True).stdout.strip()

    subprocess.run(["createdb", "etch"], env=env, check=True)
    sql("etch", "CREATE TABLE etch_proofs (id int); CREATE TABLE etch_records (id int);"
                "INSERT INTO etch_proofs SELECT generate_series(1, 30); INSERT INTO etch_records SELECT generate_series(1, 7)")
    sql.env = env
    yield sql
    subprocess.run([f"{PG_BIN}/pg_ctl", "-D", data, "-m", "immediate", "stop"], capture_output=True, check=False)


@pytest.fixture
def run(tmp_path, pg):
    bin_, remote, sent, keys = tmp_path / "bin", tmp_path / "remote", tmp_path / "sent", tmp_path / "keys"
    bin_.mkdir(), remote.mkdir(), keys.mkdir(mode=0o700)
    # docker compose exec -T postgres CMD ARGS...: CMD runs against the test's Postgres. bad-dump cuts pg_dump short,
    # lost-rows leaves etch_records' rows out of it.
    (bin_ / "docker").write_text(
        f'#!/bin/bash\nif [ "$5" = pg_dump ] && [ -e {tmp_path}/bad-dump ]; then "${{@:5}}" | head -c 600; exit; fi\n'
        f'[ "$5" = pg_dump ] && [ -e {tmp_path}/lost-rows ] && set -- "$@" --exclude-table-data=etch_records\n'
        f'exec "${{@:5}}"\n')
    # rclone copyto SRC remote:NAME / lsf --format s remote:NAME / delete remote: --include GLOB --min-age Nd, with
    # "remote:" a folder here. remote:/NAME would be the remote's root, not its default folder.
    (bin_ / "rclone").write_text(
        f'#!/bin/bash\n[ -e {tmp_path}/offsite-down ] && {{ echo "couldn\'t connect" >&2; exit 1; }}\n'
        f'for a; do [[ $a == remote:/* ]] && {{ echo "not the root: $a" >&2; exit 1; }}; done\n'
        f'case $1 in copyto) cp "$2" {remote}/"${{3#remote:}}";; lsf) stat -c %s {remote}/"${{4#remote:}}";;\n'
        f'  delete) [ "$2" = remote: ] && find {remote} -name "$4" -mtime +"${{6%d}}" -delete;; *) exit 2;; esac\n')
    for f in ("docker", "rclone"):
        (bin_ / f).chmod(0o755)
    gpg = {**os.environ, "GNUPGHOME": str(keys)}
    subprocess.run(["gpg", "--batch", "--passphrase", "", "--quick-gen-key", "backup@test", "future-default",
                    "default", "never"], env=gpg, check=True, capture_output=True)
    (tmp_path / "backup.pub").write_bytes(subprocess.run(["gpg", "--export", "--armor"], env=gpg, check=True,
                                                         capture_output=True).stdout)
    (tmp_path / "backup.conf").write_text(f"ETCH_BACKUP_KEY={tmp_path}/backup.pub\nETCH_BACKUP_REMOTE=remote:\n")
    (tmp_path / "alert.sh").write_text(f'alert_send() {{ printf "%s\\n%s\\n--\\n" "$1" "$2" >> {sent}; }}\n')
    env = {**pg.env, "PATH": f"{bin_}:{pg.env['PATH']}", "ETCH_BACKUP_CONF": str(tmp_path / "backup.conf"),
           "ETCH_ALERT_LIB": str(tmp_path / "alert.sh"), "ETCH_BACKUP_STATE": str(tmp_path / "state")}

    def go() -> tuple[int, str]:
        code = subprocess.run([SCRIPT], env=env, cwd=tmp_path, capture_output=True, check=False).returncode
        return code, sent.read_text() if sent.exists() else ""

    def restore(copy: Path) -> str:   # what Alex does with the private key: decrypt, restore, count
        plain = tmp_path / "plain.dump"
        subprocess.run(["gpg", "--batch", "-o", plain, "-d", copy], env=gpg, check=True, capture_output=True)
        subprocess.run(["createdb", "drill"], env=pg.env, check=True)
        subprocess.run(["pg_restore", "-d", "drill", "--exit-on-error", plain], env=pg.env, check=True)
        return pg("drill", "SELECT (SELECT count(*) FROM etch_proofs), (SELECT count(*) FROM etch_records)")

    go.tmp, go.remote, go.state, go.restore = tmp_path, remote, tmp_path / "state", restore
    return go


def test_a_good_night_is_offsite_encrypted_and_restores(run, pg):
    old, recent, other = run.remote / "etch-2026-11-01-0330.dump.gpg", run.remote / "etch-x.dump.gpg", run.remote / "x"
    for f, days in ((old, 31), (recent, 29), (other, 31)):
        f.touch() or os.utime(f, (time.time() - days * 86400,) * 2)
    assert run() == (0, "")
    assert not old.exists() and recent.exists() and other.exists()   # kept offsite 30 days, nothing else touched
    recent.unlink(), other.unlink()
    [copy] = run.remote.iterdir()
    assert copy.name.startswith("etch-") and copy.name.endswith(".dump.gpg")
    assert b"etch_proofs" not in copy.read_bytes()                      # encrypted, not a dump
    assert run.restore(copy) == "30|7"
    assert f"{copy.name}, {copy.stat().st_size} bytes, restored etch_proofs etch_records = 30 7" in (
        run.state / "last-good").read_text()
    assert sorted(p.name for p in run.state.iterdir()) == sorted(["last-good", "lock", copy.name])   # no plain dump left
    assert "etch_restore_check" not in pg("postgres", "SELECT string_agg(datname, ' ') FROM pg_database")


def test_a_dump_that_does_not_restore_is_not_a_backup(run, pg):
    (run.tmp / "bad-dump").touch()
    code, sent = run()
    assert code == 1 and "Etch backup FAILED" in sent and "does not restore" in sent and "Last good: never" in sent
    assert not list(run.remote.iterdir()) and not (run.state / "last-good").exists()
    assert "etch_restore_check" not in pg("postgres", "SELECT string_agg(datname, ' ') FROM pg_database")


def test_a_restore_that_lost_chain_rows_is_not_a_backup(run):
    (run.tmp / "lost-rows").touch()
    code, sent = run()
    assert code == 1 and "The restored etch_records has 0 rows, the live one had 7." in sent
    assert not list(run.remote.iterdir()) and not (run.state / "last-good").exists()


def test_an_offsite_copy_that_fails_keeps_last_good_where_it_was(run):
    assert run()[0] == 0
    good = (run.state / "last-good").read_text()
    (run.tmp / "offsite-down").touch()
    code, sent = run()
    assert code == 1 and "offsite copy to remote: failed or is not" in sent and "couldn't connect" in sent and f"Last good: {good.strip()}" in sent
    assert (run.state / "last-good").read_text() == good


def test_without_a_key_or_remote_it_alarms(run):
    (run.tmp / "backup.conf").write_text("")
    code, sent = run()
    assert code == 1 and "ETCH_BACKUP_KEY or ETCH_BACKUP_REMOTE is not set" in sent
