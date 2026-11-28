#!/bin/bash
# Alarm sink for run_guard.sh: one line in the House alerts log, which the House session reads.
# Args: [--no-telegram] [--print-path] source workspace severity summary raw instructions
while [ "${1#--}" != "$1" ]; do shift; done
LOG="${HOUSE_ALERTS:-$HOME/house/ops/alerts.log}"
printf '%s podcast: %s (details: ~/brainrot-radio/logs/; Podcast session owns the fix)\n' "$(date '+%F')" "$4" >> "$LOG" || exit 1
echo "$LOG"
