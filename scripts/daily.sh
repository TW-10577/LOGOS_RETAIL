#!/usr/bin/env bash
# The scheduled daily update, plus a catch-up for runs missed while the PC/WSL was off or asleep.
#
#   scripts/daily.sh            # run the daily update now (cron 07:30 and 12:30 use this)
#   scripts/daily.sh --catchup  # run it only if the latest scheduled slot has no successful run yet
#
# cron only fires while WSL is running and never makes up a missed slot, so crontab also calls
# --catchup at WSL start (@reboot) and every 30 minutes. The check is cheap: it reads one stamp file.
# Only one update runs at a time (flock); a second call waits up to 30 minutes, then gives up.
set -uo pipefail
cd "$(dirname "$0")/.."

STAMP=out/last_daily_ok        # time of the last successful run (out/ is git-ignored)
SLOTS="07:30 12:30"            # keep in step with the crontab
mkdir -p out

if [ "${1:-}" = "--catchup" ]; then
  now=$(date +%s); due=0
  for day in yesterday today; do                       # the latest slot that has already passed
    for t in $SLOTS; do
      s=$(date -d "$(date -d "$day" +%F) $t" +%s)
      [ "$s" -le "$now" ] && [ "$s" -gt "$due" ] && due=$s
    done
  done
  last=$(cat "$STAMP" 2>/dev/null || echo 0)
  [ "$last" -ge "$due" ] && exit 0                     # nothing missed
  # the database runs in Docker, which may still be starting after a reboot: try again next time
  docker exec ga4-gsc-postgres pg_isready -q -U retail -d retail_dashboard 2>/dev/null || {
    echo "$(date '+%F %T') catch-up: missed the $(date -d "@$due" '+%m/%d %H:%M') run, database not ready yet - will retry"; exit 0; }
  echo "$(date '+%F %T') catch-up: running the update missed at $(date -d "@$due" '+%m/%d %H:%M')"
fi

exec 9>out/daily.lock
flock -w 1800 9 || { echo "$(date '+%F %T') another update is still running - skipped"; exit 1; }
# a catch-up that waited for a running update: that run may already have covered the slot
if [ "${1:-}" = "--catchup" ] && [ "$(cat "$STAMP" 2>/dev/null || echo 0)" -ge "$due" ]; then exit 0; fi

if scripts/run.sh daily; then
  date +%s > "$STAMP"
else
  rc=$?; echo "$(date '+%F %T') daily update failed (exit $rc)"; exit $rc
fi
