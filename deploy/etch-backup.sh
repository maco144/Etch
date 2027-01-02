#!/bin/bash
# Nightly backup of Etch's Postgres (etch-backup.timer), in the compose folder. It counts only once it has been
# restored: the dump goes into a scratch database, and the append-only chain tables must hold at least the rows
# they had before the dump began. Then it is encrypted to a public key whose private half is kept off this server,
# copied offsite with rclone, the copy's size checked, and last-good touched: the beat in .advancing-targets.conf
# (27 h) watches that file, so a night that fails, or never runs, is an alarm. A failure also says why at once.
# The Assent ciphertext volume is not in it. Settings: /etc/etch-backup.conf (see etch-backup.service).
set -uo pipefail
CONF=${ETCH_BACKUP_CONF:-/etc/etch-backup.conf}
[ -e "$CONF" ] && . "$CONF"
LIB=${ETCH_ALERT_LIB:-/opt/services/.alert.sh}
. "$LIB" 2>/dev/null && type alert_send >/dev/null 2>&1 || alert_send() { echo "No alert_send from $LIB" >&2; return 1; }
STATE=${ETCH_BACKUP_STATE:-/var/lib/etch-backup}
KEY=${ETCH_BACKUP_KEY:-}         # armored public key: gpg --export --armor
REMOTE=${ETCH_BACKUP_REMOTE:-}   # rclone remote:folder
KEEP=${ETCH_BACKUP_KEEP:-7}      # encrypted copies kept in $STATE too
CHAINS=(etch_proofs etch_records)
CHECK=etch_restore_check

fail() {
  echo "Etch backup FAILED: $1" >&2
  alert_send "[rising] Etch backup FAILED" "$1
Last good: $(cat "$STATE/last-good" 2>/dev/null || echo never). Log: journalctl -u etch-backup" </dev/null
  exit 1
}
[ -s "$KEY" ] && [ -n "$REMOTE" ] || fail "ETCH_BACKUP_KEY or ETCH_BACKUP_REMOTE is not set in $CONF."
umask 077
mkdir -p "$STATE" && exec 9>"$STATE/lock" || fail "Can't write $STATE."
flock -n 9 || exit 0
work=$(mktemp -d "$STATE/run.XXXXXX") || fail "Can't write $STATE."
trap 'rm -rf "$work"; pg dropdb -U etch --if-exists $CHECK >/dev/null 2>&1' EXIT

# A wedged docker daemon is a failed night too, not a run that holds the lock for ever.
pg() { timeout 900 docker compose exec -T postgres "$@"; }
counts() { pg psql -U etch -d "$1" -v ON_ERROR_STOP=1 -Atc "SELECT $(printf '(SELECT count(*) FROM %s),' "${CHAINS[@]}" | sed 's/,$//')"; }

before=$(counts etch) || fail "Can't read the live database."
pg pg_dump -U etch -Fc etch > "$work/etch.dump" && [ -s "$work/etch.dump" ] || fail "pg_dump failed."

pg dropdb -U etch --if-exists $CHECK && pg createdb -U etch $CHECK \
  && pg pg_restore -U etch -d $CHECK --no-owner --exit-on-error < "$work/etch.dump" 2>"$work/restore.err" \
  || fail "The dump does not restore: $(tail -n 3 "$work/restore.err")"
after=$(counts $CHECK) || fail "The restored copy can't be read."
IFS='|' read -ra b <<< "$before"; IFS='|' read -ra a <<< "$after"
for i in "${!CHAINS[@]}"; do
  [ "${a[i]:-0}" -ge "${b[i]}" ] || fail "The restored ${CHAINS[i]} has ${a[i]:-no} rows, the live one had ${b[i]}."
done
pg dropdb -U etch $CHECK

name=etch-$(date -u +%F-%H%M).dump.gpg
export GNUPGHOME=$work/gnupg && mkdir "$GNUPGHOME" \
  && gpg --batch --quiet --trust-model always --recipient-file "$KEY" -o "$work/$name" -e "$work/etch.dump" \
  || fail "gpg could not encrypt it with $KEY."
size=$(stat -c %s "$work/$name")
timeout 1800 rclone copyto "$work/$name" "$REMOTE/$name" 2>"$work/rclone.err" \
  && [ "$(timeout 300 rclone lsf --format s "$REMOTE/$name")" = "$size" ] \
  || fail "The offsite copy to $REMOTE failed: $(tail -n 3 "$work/rclone.err")"

mv "$work/$name" "$STATE/$name"
ls -1t "$STATE"/etch-*.dump.gpg | tail -n +$((KEEP + 1)) | xargs -r rm -f
echo "$(date -u '+%F %H:%M UTC'): $name, $size bytes, restored ${CHAINS[*]} = ${a[*]}" > "$STATE/last-good"
