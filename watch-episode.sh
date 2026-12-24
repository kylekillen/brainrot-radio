#!/bin/bash
# watch-episode.sh — is today's Killen Time run alive, dead, or missing? Alarm if it is
# not going to ship. Run by launchd every 10 min (com.mojo.brainrot-watch); cheap, idempotent.
#
# Covers what generate-episode.sh's own EXIT trap cannot: SIGKILL (check-episode.sh
# `kill -9`s stale claude processes), power loss, a run that hangs, and a run that never
# started at all. Each distinct problem alarms ONCE per day (marker files in $RG_DIR).
#
# Env for tests: BRAINROT_DIR, RG_DIR, RG_ALARM_BIN, WATCH_NOW (epoch), WATCH_HOUR, WATCH_TODAY.

BRAINROT_DIR="${BRAINROT_DIR:-/Users/kylekillen/brainrot-radio}"
RG_DIR="${RG_DIR:-$BRAINROT_DIR/.tmp}"
RG_WORKSPACE="$BRAINROT_DIR"
. "$BRAINROT_DIR/run_guard.sh"

NOW="${WATCH_NOW:-$(date +%s)}"
HOUR="${WATCH_HOUR:-$(date +%H)}"; HOUR=$((10#$HOUR))
TODAY="${WATCH_TODAY:-$(date +%Y-%m-%d)}"
LOG="$BRAINROT_DIR/logs/watch-episode.log"
HANG_MIN="${HANG_MIN:-75}"          # no progress for this long while the pid lives = hung
DEADLINE_HOUR="${DEADLINE_HOUR:-8}" # no episode and nothing running by here = alarm
mkdir -p "$BRAINROT_DIR/logs" 2>/dev/null
log() { echo "[$(date '+%Y-%m-%d %H:%M:%S')] $1" >> "$LOG"; }

# Outside the production window there is nothing to watch.
[ "$HOUR" -ge 5 ] && [ "$HOUR" -lt 13 ] || exit 0

# Published: done — but only if it is actually audible. The old test was
# `[ -f output/killen-time-${TODAY}.mp3 ] && exit 0`, which stood the watcher down
# on any file at that path, including one mixer.py left silent or truncated. That
# is the same hole check-episode.sh had. An MP3 that exists but holds no audio is
# a failed episode, so fall THROUGH and let the bad-audio alarm below fire.
#
# Audible is not published either: the MP3 lands at Mix, before Publish. A run killed
# or failed in between left a good file and no alarm (2026-12-23). So stand down only
# if a run today declared ok, or no run today is unfinished (e.g. a hand-made episode).
MP3="output/killen-time-${TODAY}.mp3"
bad_audio=""
shopt -s nullglob
ran_ok=0; unfinished=0
for f in "$RG_DIR"/run-state-*.env; do
    [ "$(rg_get "$f" date)" = "$TODAY" ] || continue
    case "$(rg_get "$f" state)" in ok) ran_ok=1 ;; running|failed) unfinished=1 ;; esac
done
if [ -f "$BRAINROT_DIR/$MP3" ]; then
    if verdict="$(cd "$BRAINROT_DIR" && python3 audio_truth.py "$MP3" 2>&1)"; then
        if [ "$ran_ok" = "1" ] || [ "$unfinished" = "0" ]; then exit 0; fi
    else
        bad_audio="$(printf '%s\n' "$verdict" | tail -1 | cut -c1-200)"
        [ -n "$bad_audio" ] || bad_audio="audio check failed with no output"
    fi
fi

# once <key> <summary> <raw>: alarm at most once per (day, key).
once() {
    local marker="$RG_DIR/watch-alarmed-${TODAY}-$1"
    [ -f "$marker" ] && return 0
    log "ALARM: $2"
    if RG_STATE_FILE_OVERRIDE="$marker" rg_alarm "$marker" "$2" "$3"; then :; else log "alarm NOT spooled for $1 — will retry"; fi
}

alive_run=0
problem_seen=0
for f in "$RG_DIR"/run-state-*.env; do
    [ "$(rg_get "$f" date)" = "$TODAY" ] || continue
    state="$(rg_get "$f" state)"; rid="$(rg_get "$f" run_id)"; pid="$(rg_get "$f" pid)"
    case "$state" in
        running)
            if [ -n "$pid" ] && kill -0 "$pid" 2>/dev/null; then
                alive_run=1
                beat="$(rg_get "$f" heartbeat)"; step="$(rg_get "$f" step)"
                if [ $(( (NOW - ${beat:-$NOW}) / 60 )) -ge "$HANG_MIN" ]; then
                    problem_seen=1
                    once "hung-$rid" "brainrot-radio run $rid looks HUNG: no progress for $(( (NOW - beat) / 60 )) min (pid $pid alive) — last step: $step" "state file $f"
                fi
            else
                # Died without the EXIT trap running (SIGKILL / power loss).
                problem_seen=1
                once "dead-$rid" "brainrot-radio run $rid DIED SILENTLY (pid $pid gone, no success or failure line) — last step: $(rg_get "$f" step)" "state file $f"
            fi ;;
        failed)
            # The run's own trap alarms; this is the retry if that alarm never spooled.
            problem_seen=1
            if [ "$(rg_get "$f" alarmed)" != "1" ]; then
                RG_STATE_FILE_OVERRIDE="$f" rg_alarm "$f" "brainrot-radio run $rid failed: $(rg_get "$f" reason)" "state file $f"
            fi ;;
    esac
done

# An MP3 with no listenable audio, and no run still working on it: say so now, not at the deadline.
if [ -n "$bad_audio" ] && [ "$alive_run" = "0" ] && [ "$problem_seen" = "0" ]; then
    problem_seen=1
    once "bad-audio" "brainrot-radio: a playable episode for $TODAY has not shipped; the file failed its audio check — $bad_audio" "$MP3"
fi

# Nothing running and nothing shipped by the deadline: alarm once, whatever the reason.
# (A failed/dead/hung run has already alarmed above — don't page twice for the same miss.)
if [ "$alive_run" = "0" ] && [ "$problem_seen" = "0" ] && [ "$HOUR" -ge "$DEADLINE_HOUR" ]; then
    once "no-episode" "brainrot-radio: no episode for $TODAY as of $(date -r "$NOW" '+%H:%M' 2>/dev/null || date -d "@$NOW" '+%H:%M') and no run in progress — Kyle's daily show has not shipped" "see logs/check-episode.log and .tmp/run-state-*.env"
fi
exit 0
