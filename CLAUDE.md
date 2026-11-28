# Killen Time

Personalized news show — two AI hosts discuss the top stories from a
profile-driven feed list. Multiple episodes per day. Companion to Kyle's Killen
Time Substack. **Cost per episode: $0.00** (script written in a Claude Code
session; TTS and mixing are free).

This file holds only the true globals — the things that apply to *every* session.
Task-specific detail lives in the AI layer below and is loaded on demand, so no
session carries context it doesn't need.

## The show (Kyle, 2026-11-28)
1. What was decided about our system since the last episode (`~/house/ops/changes.md`).
2. Summaries of new, unfinished episodes in Kyle's Spotify podcast feed, so he need not listen.
3. A short round of other news.
No prediction markets, no deal-making minutiae, no agent how-to on air (findings go to the
House session, which decides). Length follows the feed. No model QC panel.

`generate-episode.sh`: `spotify_feed.py` → `ingest.py` + `x_pulse.py` + `story_research.py` →
`write_show.py` (one no-tools `claude -p` per part) → voice → mix → publish → research desk.
The `.claude/commands/` and per-beat docs describe the older show.

## Voices
- **BASIL** (Kokoro `bm_daniel`) — Anchor, confident, leads segments.
- **BROOKE** (Kokoro `af_heart`) — Commentator, analytical, adds perspective.

TTS engine: Kokoro (local MLX, `mlx-community/Kokoro-82M-bf16`). Fallback: Edge
TTS (`--engine edge`).

## Script format
`[BASIL]`, `[BROOKE]`, `[TRANSITION]` only. File: `scripts/killen-time-YYYY-MM-DD.txt`.

## Files

| File | Purpose |
|------|---------|
| `generate-episode.sh` | Production entrypoint (launchd): ingest → research desk → 2-pass write → QC → render → mix → publish |
| `ingest.py` | RSS + YouTube + podcast + Twitch fetch, score, rank, dedup |
| `transcribe.py` | mlx-whisper transcription engine (podcast.py + twitch.py) |
| `substack.py` | Substack full-article pipeline → `.tmp/articles/` |
| `podcast.py` | Podcast RSS download + transcription |
| `twitch.py` | Twitch VOD download + transcription |
| `youtube.py` | YouTube transcript pipeline |
| `positions.py` | Kalshi position change tracker (Locksy, Foster) |
| `voice.py` | TTS rendering (2 voices), cleans stale segments |
| `mixer.py` | FFmpeg concat + loudness normalization |
| `artwork.py` | Per-episode artwork generation |
| `config.py` | Constants, paths, voice assignments, publishing config |
| `publish.py` | Upload MP3 to GitHub Releases, generate RSS, push to Pages |
| `cleanup-scratch.sh` | Prune old `.tmp` media scratch (disk-fill guard) |
| `feeds.json` | Feed list + podcast configs + Twitch channels |
| `beats.json` | Beat reporter definitions (source of truth for active beats) |
| `profile.json` | Interest graph from X follows + Spotify podcasts |
| `build-pitches/` | Durable Build-Pitch-of-the-Day records |
| `scripts/` | Archived scripts + `.covered-*.json` tracking |
| `output/` | Final MP3s |
| `.tmp/` | Cached transcripts, downloaded audio, build-pitch summary |

## Automated schedule (2026-11-28)
launchd: `com.house.podcast` runs `generate-episode.sh` at 5:30; `com.house.podcast-check` runs
`check-episode.sh` (recovery) and `watch-episode.sh` (alarms) at 6:45, 7:30, 8:15 and 9:30.
Alarms land in `~/house/ops/alerts.log`. Plists are in `launchd/`. The show is owned by the
Podcast session in `~/house/writing/podcast`. Research findings go to that folder's
`findings/`; what changed is read from `~/house/ops/changes.md`.
`PODCAST_DRY_RUN=1` does everything except publish (use a copy of the repo).

## Known Issues
- Anthropic blog RSS returns 404; The Diff (Substack) 400; The Economist 403
  (paywall); The Free Press returns empty.
- Edge TTS voices are staccato (need SSML/longer segments) — Kokoro is primary.
- No intro/outro music yet (only silence pads).
- HiveLive (X Spaces) not yet capturable — monitoring X feed only.
- `youtube.py` truncates transcripts to 2000 chars and skips channels with no
  channel_id (why the Build-Pitch Reporter pulls full transcripts itself).
