#!/bin/bash
# Sends each "Billing ALARM:" line (CRITICAL, etch.billing; etch/billing.py _alarm) from etch's container log to Alex
# through rising-services' alert path, once per line. Every 5 minutes from etch-billing-alarms.timer, in the compose
# folder. A log it can't read is an alarm too, once until it can read it again.
# The line names the namespace id, Square ids, amounts and Square's dispute reason, never customer data, so
# alert_send may make a task of it.
set -uo pipefail
LIB=${ETCH_ALERT_LIB:-/opt/services/.alert.sh}
. "$LIB" && type alert_send >/dev/null 2>&1 || { echo "No alert_send from $LIB: Billing ALARM lines can't be sent" >&2; exit 1; }
STATE=${ETCH_ALARM_STATE:-/var/lib/etch-billing-alarms}
OVERLAP=600   # seconds each read reaches back before the last one; what it finds again is already in $STATE/seen

mkdir -p "$STATE" && exec 9>"$STATE/lock" || { alert_send "[rising] Etch billing alarm check FAILED" \
  "Can't write $STATE, so Billing ALARM lines are not being sent."; exit 1; }
flock -n 9 || exit 0
touch "$STATE/seen"

now=$(date -u +%s)
since=()
[ -s "$STATE/last" ] && since=(--since "$(date -u -d "@$(( $(cat "$STATE/last") - OVERLAP ))" +%Y-%m-%dT%H:%M:%SZ)")
found=$(mktemp) && err=$(mktemp) && trap 'rm -f "$found" "$err"' EXIT
# A wedged docker daemon is an unreadable log too, not a run that holds the lock forever.
if ! log=$(timeout 120 docker compose logs --no-color --no-log-prefix --timestamps "${since[@]}" etch 2>"$err"); then
  [ -e "$STATE/unreadable" ] || alert_send "[rising] Etch billing alarm check can't read the log" \
    "docker compose logs etch failed or hung, so Billing ALARM lines are not being sent until it works again:
$(grep -iE 'error|denied|no such|cannot' "$err" | tail -n 3)" && touch "$STATE/unreadable"
  exit 1
fi
rm -f "$STATE/unreadable"

status=0
while IFS= read -r line; do
  key=$(printf '%s' "$line" | sha256sum | cut -c1-64)
  if grep -qx "$key" "$STATE/seen" || alert_send "[rising] Etch Billing ALARM" "${line#*Billing ALARM: }

Logged: ${line%% *}. What to do: docs/BILLING.md in Etch."; then
    echo "$key" >> "$found"
  else
    status=1   # not marked seen, so the next run sends it again
  fi
done < <(printf '%s\n' "$log" | grep -E '^[^ ]+ [^ ]+ [^ ]+ CRITICAL etch\.billing Billing ALARM: ')

# Keep only what the next read can find again. After a failed send the next read starts where this one did.
mv "$found" "$STATE/seen" || exit 1
[ $status = 0 ] && echo "$now" > "$STATE/last"
exit $status
