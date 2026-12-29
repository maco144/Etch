#!/bin/bash
# Sends each billing alarm etch saved (etch_billing_alarms; etch/billing.py _alarm) to Alex through rising-services'
# alert path, once: `etch-billing alarms` lists those not yet sent, and each one sent is marked sent in the database,
# so none is lost when the container is recreated and none repeats. Every 5 minutes from etch-billing-alarms.timer,
# in the compose folder. A check that can't run is an alarm too, once until it runs again.
# The alarms name the namespace id, Square ids, amounts and Square's dispute reason, never customer data, so
# alert_send may make a task of them.
set -uo pipefail
LIB=${ETCH_ALERT_LIB:-/opt/services/.alert.sh}
. "$LIB" && type alert_send >/dev/null 2>&1 || { echo "No alert_send from $LIB: billing alarms can't be sent" >&2; exit 1; }
STATE=${ETCH_ALARM_STATE:-/var/lib/etch-billing-alarms}

mkdir -p "$STATE" && exec 9>"$STATE/lock" || { alert_send "[rising] Etch billing alarm check FAILED" \
  "Can't write $STATE, so billing alarms are not being sent."; exit 1; }
flock -n 9 || exit 0

err=$(mktemp) && trap 'rm -f "$err"' EXIT
# A wedged docker daemon is a check that can't run too, not a run that holds the lock forever.
alarms() { timeout 120 docker compose exec -T etch etch-billing alarms "$@" 2>"$err"; }
failed() {
  [ -e "$STATE/failing" ] || alert_send "[rising] Etch billing alarm check FAILED" \
    "etch-billing alarms $1 failed or hung, so billing alarms are not being sent until it works again:
$(grep -iE 'error|denied|no such|cannot|not running' "$err" | tail -n 3)" && touch "$STATE/failing"
  exit 1
}

list=$(alarms) || failed "(list)"
# Sent by an earlier run whose --sent failed: marked below, never sent again.
touch "$STATE/unmarked" || failed "(state)"
mapfile -t sent < "$STATE/unmarked"
status=0
while IFS=$'\t' read -r id raised message; do
  [ -n "$id" ] || continue
  grep -qx "$id" "$STATE/unmarked" && continue
  # stdin is the list, so alert_send must not read it.
  if alert_send "[rising] Etch Billing ALARM" "$message

Raised: $raised. What to do: docs/BILLING.md in Etch." </dev/null; then
    sent+=("$id")
    echo "$id" >> "$STATE/unmarked"
  else
    status=1   # not marked sent, so the next run sends it again
  fi
done <<< "$list"
[ ${#sent[@]} = 0 ] || alarms --sent "${sent[@]}" >/dev/null || failed "--sent"
: > "$STATE/unmarked"
rm -f "$STATE/failing"
exit $status
