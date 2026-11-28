#!/bin/bash
# Check if today's Killen Time episode was published.
# Run via launchd at multiple times throughout the morning.
# If no episode exists and pipeline is hung or not running, trigger recovery.

# Env-overridable, like watch-episode.sh already is. With the path hardcoded,
# running this script from a test wrote its verdict into the LIVE
# logs/check-episode.log and its verdict about the LIVE output/ directory — i.e.
# a test could report on, or act on, Kyle's real episode. Override in tests.
BRAINROT_DIR="${BRAINROT_DIR:-/Users/kylekillen/brainrot-radio}"
TODAY="${CHECK_TODAY:-$(date '+%Y-%m-%d')}"
TODAY_COMPACT=${TODAY//-/}
LOGFILE="$BRAINROT_DIR/logs/check-episode.log"

log() {
    echo "[$(date '+%Y-%m-%d %H:%M:%S')] $1" >> "$LOGFILE"
}

# Success: episode MP3 exists. Existing is NOT the same as audible — see below.
OUTPUT_FILE="$BRAINROT_DIR/output/killen-time-${TODAY}.mp3"
if [ -f "$OUTPUT_FILE" ]; then
    SCRIPT_FILE="$BRAINROT_DIR/scripts/killen-time-${TODAY}.txt"
    WORDS=$(wc -w < "$SCRIPT_FILE" 2>/dev/null | tr -d ' ')

    # An MP3 that exists but holds no audible audio is a failed episode, not a
    # shipped one. This line used to be `OK: Episode published ($WORDS words)` on
    # the strength of file existence alone — the word count came from the SCRIPT,
    # so a silent render reported a healthy show. Verify the audio itself.
    if AUDIO_VERDICT=$(cd "$BRAINROT_DIR" && python3 audio_truth.py "$OUTPUT_FILE" 2>&1); then
        log "OK: Episode published ($WORDS words) — $AUDIO_VERDICT"
        RC=0
    else
        # Loud, and the non-zero exit below means launchd sees a failed run.
        # Deliberately NOT deleting the file: it is the evidence, and the MP3's
        # existence is what makes generate-episode.sh stand down on a retry.
        log "FAIL: Episode MP3 exists but has no audible audio — $AUDIO_VERDICT"
        log "FAILURE DETAIL: $OUTPUT_FILE"
        RC=1
    fi


    exit "$RC"
fi

# A live generation holds the day's lock (watch-episode.sh alarms if it hangs).
LOCK_PID=$(cat "$BRAINROT_DIR/.tmp/generate-${TODAY}.lock" 2>/dev/null || true)
if [ -n "$LOCK_PID" ] && kill -0 "$LOCK_PID" 2>/dev/null; then
    log "WAIT: generation still running (pid $LOCK_PID)"
    exit 0
fi

# Nothing running, no episode — recovery needed
log "FAIL: No episode for $TODAY and nothing running"

LAST_LOG=$(ls -t "$BRAINROT_DIR"/logs/generate-${TODAY_COMPACT}*.log 2>/dev/null | head -1)
if [ -n "$LAST_LOG" ]; then
    FAILURE=$(grep -E 'TIMED OUT|FAILED|aborting' "$LAST_LOG" | tail -3)
    log "Failure details: $FAILURE"
fi

RECOVERY_LOG="$BRAINROT_DIR/logs/recovery-${TODAY_COMPACT}.log"
if [ -f "$RECOVERY_LOG" ]; then
    RECOVERY_SIZE=$(wc -c < "$RECOVERY_LOG" 2>/dev/null | tr -d ' ')
    # If the recovery log is tiny (<100 bytes), it crashed immediately — allow retry
    if [ "${RECOVERY_SIZE:-0}" -gt 100 ]; then
        log "SKIP: Recovery already attempted today (see $RECOVERY_LOG, $RECOVERY_SIZE bytes)"
        exit 1
    fi
    log "Recovery log is empty, allowing retry"
fi

log "RECOVERY: Starting generate-episode.sh"
nohup /usr/bin/env \
    HOME=/Users/kylekillen \
    PATH=/Users/kylekillen/.local/bin:/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin \
    SHELL=/bin/bash \
    /bin/bash -l -c "cd '$BRAINROT_DIR' && source venv/bin/activate && bash generate-episode.sh" \
    >> "$RECOVERY_LOG" 2>&1 &
log "Recovery PID: $!"
