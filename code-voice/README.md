# Code Voice — hear your Claude Code sessions on your phone

When any Claude Code session finishes a turn, this speaks the session's
closing summary to Kyle's phone as a **Telegram voice note** in the Killen
Time "Brooke" voice (local Kokoro). It's the substitute for the claude.ai
mobile read-aloud button (which is server-side ElevenLabs with no API).

**Goal, in Kyle's words:** "every single code session produces voice-memo
summaries." Kyle interacts by typing/dictating from his phone (Remote Control,
etc.); this is the voice coming *back*. He does not think in repos/cwds, so
nothing here requires him to.

**No exceptions as of 2026-08-29.** The COS used to be the one hard-coded
exclusion; Kyle removed it ("this role is exempt for reasons that are no longer
valid — bring it to parity so I receive verbalized turns in Telegram like the
other roles"). The COS is a standing role like every other now. See the design
note below.

## How it works (voice-OUT only)

```
A Claude Code session finishes a turn
  └─ Stop hook  (~/.claude/hooks/voice-stop.sh → code-voice/stop_hook.py)
       ├─ CODE_VOICE_MUTE=1 set?            → skip   (podcast pipeline self-mutes)
       ├─ flag /tmp/claude-voice-enabled?   → on/off + optional scoping
       ├─ wait for my FINAL prose message to settle on disk
       ├─ take the WHOLE final message (my closing summary), strip markdown
       └─ say_to_phone.py:
            ├─ POST text → local Kokoro  /v1/audio/speech (:8765) → mp3
            ├─ ffmpeg mp3 → opus/ogg
            └─ Telegram sendVoice → Kyle's phone   (his EXISTING bot, outbound only)
```

No LLM summarizer, no STT, no ccgram, no new bot. Just: extract my closing
paragraph → Kokoro → Telegram voice note.

### Why these specific design choices (hard-won — don't undo without reading)

- **Speak my last *prose* message, not "last text".** The harness writes the
  preamble line I type right before a tool call as its OWN text-only message,
  with tool calls in separate later messages. So "last text block" is often a
  preamble, not my summary. `final_prose_text()` only returns text when the
  transcript's LAST assistant message is pure prose (no tool call) — which is
  my closing summary by construction. A settle-loop waits for it to land
  (defeats a flush race where Stop fires before the final message is on disk).
- **There is no longer a per-role exclusion in code** *(removed 2026-08-29 on
  Kyle's instruction)*. The COS was excluded by IDENTITY — `is_cos_session()`
  matched an `attachment`-type transcript entry whose **path** ended in
  `observer-system/cos/CLAUDE.md`, because the COS roams directories as it
  works (cwd cycles through home, `.observer/wiki`, project dirs…) so no cwd
  rule could pin it. Kyle's ruling: the reason for the exemption is no longer
  valid and the COS should verbalize at parity with the rest of the fleet.
  Three layers held the mute and all three were cleared: the code gate, the
  `=/Users/kylekillen/observer-system/cos` line in `/tmp/claude-voice-enabled`,
  and the same line in `~/.config/codevoice/voice-scope`. **If you ever need to
  mute one role again, use the flag file — do not reintroduce a code-level
  identity gate.** Two things worth keeping from the old note: (a) match on
  attachment *path*, never *content* — matching the phrase "You are the COS"
  false-positived on 2026-07-12 because `~/observer-system/CLAUDE.md` (the
  workspace switchboard, auto-attached to any session that cd's into
  `~/observer-system`) contains the same phrase, silently muting working
  sessions for the rest of their life; (b) a roaming role needs the `=<exact
  path>` form, not a substring, since the COS's home cwd is a prefix of every
  project path.
- **Verbatim, not summarized.** An earlier Ollama summarizer dropped critical
  detail (numbers, questions). Kyle's call: speak the closing summary I
  already write, verbatim. The summarizer is OUT of this path.
- **Speak the WHOLE final message, not just its last paragraph.** An earlier
  version clipped the closing summary to its final block to keep notes short,
  but that dropped the substance above it (timelines, numbers, the actual
  conclusion) and caused signal loss — only the last sentiment reached the
  phone. `final_prose_text()` already isolates the closing message; we now
  speak all of it. This is a read-aloud substitute, and the read-aloud button
  reads everything.
- **Synthesis runs in a DETACHED helper, not a daemon thread.** A long summary
  (2-3k chars) takes 20-40s to synthesize on the warm Kokoro server. An earlier
  version ran synth in a daemon thread with `join(timeout=15)` — but daemon
  threads die when the hook process exits at 15s, severing the HTTP socket
  mid-request (server logs `[Errno 32] Broken pipe`) so the mp3 was never
  returned and the note never sent. Short notes (<15s) slipped through; every
  long one silently vanished — which looked like clipping but was total loss.
  The hook now spawns `say_to_phone.py` as a fully detached subprocess
  (`start_new_session=True`, text over stdin): it returns in ~0.4s and the child
  finishes on its own clock with no time cap. If long notes stop arriving again,
  check `server.log` for "Broken pipe" first — that's this failure mode.
- **Synthesis is serialized server-side (mlx Kokoro isn't thread-safe).** The
  server runs each HTTP request in its own thread, but concurrent
  `model.generate()` calls CRASH the whole process — so when parallel sessions
  end turns at the same time, all their notes vanished (request dies with
  `RemoteDisconnected`; launchd silently restarts the server). A global
  `_synth_lock` now serializes all synthesis: overlapping turns queue (~25s
  each) instead of crashing. The client (`say_to_phone.synth_mp3`) also retries
  with backoff. If notes go missing again, grep `server.log`: `RemoteDisconnected`
  or an unexpected "server starting" line = a crash (concurrency); "Broken pipe"
  = the older 15s-timeout bug. Ceiling: ~5+ simultaneous turns can still exceed
  the 180s client timeout for the last in line — move to a bounded queue if so.
- **Reuses Kyle's existing Telegram bot.** Sending a voice note to your own
  chat needs no BotFather/group setup — only the inbound (ccgram) path would.

## Components

| file | role |
|---|---|
| `stop_hook.py` | Stop hook: gate → identity-skip COS → extract closing summary → send. Stdlib only. |
| `say_to_phone.py` | text → Kokoro mp3 → opus → Telegram voice note. Creds from env or `~/.claude/settings.json`. |
| `server.py` | resident warm Kokoro server (`com.codevoice.server`, :8765). Serves OpenAI-compatible `/v1/audio/speech`. |
| `text_clean.py` | markdown → spoken prose (shared). |
| `restore-flag.sh` + `com.codevoice.flag.plist` | login agent: restores the flag from the persistent scope at boot (/tmp clears on reboot). |
| `~/.claude/hooks/voice-stop.sh` | wrapper registered in `~/.claude/settings.json` `hooks.Stop`. |

Runtime config (not in repo): `~/.config/codevoice/voice-scope` (persistent
flag contents), and the Telegram creds come from the `env` block of
`~/.claude/settings.json`.

## Control — the flag `/tmp/claude-voice-enabled`

Read fresh every turn (no restart ever). The persistent copy is
`~/.config/codevoice/voice-scope`; a login agent restores it to /tmp at boot.

```
(empty file, present)  → ON, UNIVERSAL — every session narrates   ← current setting
rm the file            → OFF everywhere
"<substring>"          → allowlist: only cwds containing it narrate
"!<substring>"         → exclude cwds containing it
"=<exact path>"        → exclude exactly this cwd
```

Current state: **empty (universal), with no exclusions anywhere.** Until
2026-08-29 this file held `=/Users/kylekillen/observer-system/cos` and the code
carried a second, redundant COS gate; both are gone. The cwd machinery is kept
for ad-hoc scoping but is currently unused.

```bash
curl -s 127.0.0.1:8765/health           # Kokoro server warm?
tail -f code-voice/phone_hook.log        # what the hook spoke / skipped
launchctl list | grep codevoice          # server + flag-restore agents
```

## Muting non-interactive jobs

The 5:30 AM podcast pipeline exports `CODE_VOICE_MUTE=1` (one line in
`generate-episode.sh`); the hook hard-skips any turn with that env set. Any
other automated job can self-mute the same way.

## Dormant (kept, not used)

Built during exploration, then dropped when Kyle clarified he only needs
voice-OUT: `stt_server.py` (local Whisper, `com.codevoice.stt` — unloaded),
ccgram (`uv tool install ccgram`, patched for local Kokoro/Whisper — for a
future two-way voice-IN path), and the Ollama summarizer. Research:
`~/.observer/wiki/research/phone-voice-claude-code-2026-06-08.md`.
The full chronology is in `../STATUS.md` under "Code Voice".

## Dictate gateway (phone dictation on our Parakeet) — `dictate_gateway.py`

Kyle's Wispr-Flow replacement. LaunchAgent `com.codevoice.dictate`, 127.0.0.1:8767,
reached from the tailnet only via `tailscale serve --bg --set-path /dictate http://127.0.0.1:8767`
→ `https://kyles-mac-mini.tailb7cb3e.ts.net/dictate/`.

- `POST /v1/audio/transcriptions` — OpenAI-compatible; Parakeet (:8766) then a local
  cleanup pass (ollama `qwen3.6:35b-a3b`, no-think, temp 0). `?raw=1` skips cleanup.
  A cold cleanup model never blocks: raw text returns and the model warms in the background.
  The Android **Dictate** keyboard's "own server" points at `…/dictate/v1`.
- `GET /` — long-form recorder page (record → transcribe → copy) with history.
- `POST /v1/chat/completions` — local model, for the keyboard's optional rewording.
- History: `~/.observer/dictation/history.jsonl`; failed uploads kept as `failed-*.bin`.

### Latency design (2026-09-24 — phone round trip 30-60 s → ~2 s)

- **STT**: every upload is transcoded to 16 kHz mono wav with ffmpeg, then run through
  Parakeet on the **CPU** (`onnx-asr`, int8; `pip install "onnx-asr[cpu,hub]"` in the venv).
  The MLX Parakeet loader rejects Chrome's webm ("unsupported file format") and used to
  drop every take onto a cold Whisper (25 s); the MLX path is now only the fallback. CPU
  rather than GPU because the fleet's big model saturates the GPU. A keep-hot ping every
  15 s stops the weights being swapped out.
- **Cleanup**: its own small model (`qwen3:4b-instruct-2507-q4_K_M`, 4k context) on its own
  ollama, `com.codevoice.ollama` on :11435 (`OLLAMA_MAX_LOADED_MODELS=1` on the shared :11434
  means a second model there would evict the big one). Kyle waits at most `CLEAN_BUDGET`
  (3 s) for cleanup, then gets the raw text.
- **Priority**: `qos.py` marks the STT/gateway threads user-interactive; the mini runs at
  load average ~10-19 and this alone cut CPU transcription under load from 1.6-4 s to 0.4-1.2 s.
- Uploads under 1 KB (empty/aborted recordings) get a 400; the page doesn't send them.
- Check it: `python3 code-voice/bench_dictate.py --runs 5 --load 2`.

Rollback: `launchctl bootout gui/$UID/com.codevoice.dictate` and
`tailscale serve --set-path /dictate off`.

### Engine: Cohere Transcribe 2 Nano, Parakeet fallback (2026-12-09)

- `cohere_stt.py` (127.0.0.1:8768) runs Cohere Transcribe 2 Nano (450M, Apache 2.0, MLX via
  mlx-audio's `cohere_asr_v2`) in **clean** mode: fillers out, punctuation and capitals in, done by
  the speech model itself. A speech model cannot "answer" what it hears, so there is no LLM anywhere
  on the dictation path. Venv: `~/.local/share/codevoice-cohere` (mlx-audio pinned to git
  602f00a). The gateway starts and supervises it as a child (restarts it within ~40 s if it dies),
  so restarting `com.codevoice.dictate` restarts both.
- The gateway tries Cohere first (timeout 8 s + 8 s/MB), then Parakeet :8766. `/dictate/health`
  shows `engine` and Cohere's state; every history row records `engine` and `audio_bytes`.
- The last 40 uploads are kept in `~/.observer/dictation/audio/*.multipart` so a bad transcript can be
  replayed (`curl -H "Content-Type: multipart/form-data; boundary=..."`, or re-post the file part).
- Measured on the mini (bench in `~/dictation-bench`): 2-minute take 1.0 s idle / 1.6 s with
  Inkling generating on the GPU, ~1.1 GB RSS; Parakeet CPU int8 1.9 s / 3.2 s, 2.3-3.3 GB.
- Rollback to Parakeet only: add `DICTATE_ENGINE=parakeet` to the plist env and
  `launchctl kickstart -k gui/$UID/com.codevoice.dictate`. Previous code:
  `dictate_gateway.py.bak-2026-12-09-pre-cohere`.
- The qwen3:4b cleanup model on :11435 is only loaded if `DICTATE_LLM_POLISH=1`.

### Cohere server on nanoattention (Zig + Metal), 2026-12-09

- Since task t_ce8845d1 the server on :8768 is `nano_stt.py` (same API, same Cohere Nano model,
  clean mode) running nanoattention v0.3.81 (github.com/justrach/nanoattention) built from source:
  a persistent `cohere_serve` worker on the libcohere C API, with `cohere-cli` as per-request
  fallback. Binaries, Q8 checkpoint (converted locally from the HF snapshot) and PROVENANCE.txt:
  `~/.local/share/codevoice-nano`. Test kit and raw numbers: `~/nanoattention-test`.
- Measured over HTTP on 39 real takes x 50 rounds vs `cohere_stt.py`: word output 99.9% identical
  (4 words in 4,645; nano keeps one spoken "it's a, it's a" repeat), short takes 0.06 s vs 0.10 s,
  2-minute takes 0.6 s vs 1.1 s, ~0.3 GB vs ~3.7-4.3 GB footprint, 0 errors in ~2,000 runs.
- If `nano_stt.py` dies 3 times in 10 min the gateway switches to `cohere_stt.py` until restart.
- Rollback to MLX: `launchctl setenv DICTATE_COHERE_BACKEND mlx && launchctl kickstart -k
  gui/$UID/com.codevoice.dictate` (or put it in the plist env).

### Live dictation (text appears while Kyle speaks), 2026-12-09

- `dictate_realtime.py` (ws://127.0.0.1:8769/v1/realtime, Cohere venv, supervised by the gateway)
  speaks the slice of the OpenAI realtime protocol the Dictate keyboard uses for "a server of your
  own" (Dictate #249). At each pause it sends that stretch to Nano and streams the text back as a
  preview; when Kyle stops, the whole take is transcribed once more (2 min ~1.1 s) and that final
  replaces the preview, so kept text is full quality. Final falls back to Parakeet, then to the
  stitched preview pieces. History rows: `source=keyboard-live`; log `dictate_realtime.log`.
- Tailscale: `tailscale serve --bg --set-path /dictate/v1/realtime http://127.0.0.1:8769/v1/realtime`.
- Phone (Dictate): AI providers > Custom server > "Real-time streaming" ON; Dictate > Recording >
  Real-time transcription = "Show the text while I speak". If the socket fails, Dictate falls back
  to the normal upload on its own.
- Test: `~/.local/share/codevoice-cohere/bin/python ~/dictation-bench/rt_client.py <audio> wss://kyles-mac-mini.tailb7cb3e.ts.net/dictate/v1/realtime 2`
- Rollback: phone setting Real-time transcription = Off (or `DICTATE_REALTIME=0` in the plist env).
- Phone Tailscale is set to Always-on VPN (Android Settings > Network > VPN > Tailscale gear), so it
  reconnects after a reboot or app update; without it the phone silently can't reach the mini.
