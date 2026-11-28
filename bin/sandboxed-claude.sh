#!/bin/bash
# sandboxed-claude.sh [claude args...] — run the claude CLI for a step that READS THE
# OPEN WEB inside a macOS Seatbelt box (bin/agent_sandbox.py), so a poisoned page can't
# turn into a stolen key or an action taken as Kyle.
#  * no MCP servers (no Gmail/Drive/Calendar connectors), no user settings, hooks or memory
#  * credential stores and family-finance unreadable; env scrubbed
#  * writes only to the pipeline's data folders — never its own code, which publish runs unfenced
# BRAINROT_CLAUDE_SANDBOX=off is the manual escape hatch.
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
CLAUDE_BIN="${CLAUDE_BIN:-/Users/kylekillen/.local/bin/claude}"
SANDBOX_PY="${SANDBOX_PY:-$HERE/bin/agent_sandbox.py}"
KEEP_ENV=(BEAT_LEDGER_DIR COVERED_DEFER CODE_VOICE_MUTE RG_RUN_ID RG_DIR PODCAST_ENGINE BRAINROT_DIR CLAUDE_CODE_DISABLE_AUTO_MEMORY)
export CLAUDE_CODE_DISABLE_AUTO_MEMORY=1
FENCE=(--strict-mcp-config --setting-sources project)

if [ "${BRAINROT_CLAUDE_SANDBOX:-on}" = "off" ]; then
    echo "sandboxed-claude: ⚠️  BRAINROT_CLAUDE_SANDBOX=off — running claude UNFENCED" >&2
    exec "$CLAUDE_BIN" "$@"
fi

if [ -f "$SANDBOX_PY" ] && [ "$(/usr/bin/env python3 "$SANDBOX_PY" available 2>/dev/null)" = "sandbox-exec-ok" ]; then
    if [ -n "${BRAINROT_SANDBOX_WRITE:-}" ]; then
        writes=(--write "$BRAINROT_SANDBOX_WRITE")
    else
        writes=()
        for d in .tmp scripts build-pitches data status.d logs; do
            mkdir -p "$HERE/$d"; writes+=(--write "$HERE/$d")
        done
    fi
    keep=()
    for n in "${KEEP_ENV[@]}"; do keep+=(--keep-env "$n"); done
    exec /usr/bin/env python3 "$SANDBOX_PY" exec "${writes[@]}" "${keep[@]}" -- "$CLAUDE_BIN" "${FENCE[@]}" \
        --tools "Bash,Read,Write,Edit,Glob,Grep,WebSearch,WebFetch,Agent,TodoWrite" "$@"
fi

echo "sandboxed-claude: ⚠️  Seatbelt unavailable — DEGRADED: scrubbed env, no shell tool" >&2
env_args=()
for n in PATH HOME USER LOGNAME SHELL LANG LC_ALL TERM TMPDIR "${KEEP_ENV[@]}"; do
    [ -n "${!n+x}" ] && env_args+=("$n=${!n}")
done
exec env -i "${env_args[@]}" "$CLAUDE_BIN" "${FENCE[@]}" --tools "Read,Write,Edit,WebSearch,WebFetch" "$@"
