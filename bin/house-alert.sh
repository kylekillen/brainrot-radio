#!/bin/bash
# Alarm sink for run_guard.sh. Writes the House alerts log AND a Hermes spool that the
# killen-time cron job "podcast-alerts" (kt-podcast merged into killen-time 2026-12-08) delivers to Kyle's Discord channel.
# Args: [--no-telegram] [--print-path] source workspace severity summary raw instructions
while [ "${1#--}" != "$1" ]; do shift; done
LOG="${HOUSE_ALERTS:-$HOME/house/ops/alerts.log}"
SPOOL="${PODCAST_ALERT_SPOOL:-$HOME/.hermes/profiles/killen-time/podcast-alerts.spool}"
LINE="$(date '+%F %H:%M') podcast ALARM: $4 (details: ~/brainrot-radio/logs/)"
printf '%s\n' "$LINE" >> "$SPOOL" || exit 1
printf '%s podcast: %s (details: ~/brainrot-radio/logs/)\n' "$(date '+%F')" "$4" >> "$LOG" 2>/dev/null || true
echo "$SPOOL"
