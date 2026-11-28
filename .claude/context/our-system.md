# How our agents work now (for the research desk; never read aloud)

Since 2026-11-28. A Mac mini hosts a few long-running Claude Code sessions (one per area of
work), reached from the Claude app on phone and laptop through Remote Control, kept alive by a
small launchd script. Memory is Claude Code's built-in auto memory plus per-folder CLAUDE.md
files. No custom orchestrator, scheduler, dashboard or memory service: the earlier home-built
system was retired. Scheduled work is plain launchd. Web logins go through a signed-in Chrome
driven over CDP. The owner is not a programmer; he only reads chat and push notifications.
This podcast is a shell pipeline of headless `claude -p` steps (sonnet) in a macOS sandbox:
feed transcripts, one no-tools call per summary, local Kokoro voices, RSS publish, then research.

Priorities: (1) protect the owner's attention for screenwriting; (2) multiple agents carrying
business projects forward without him; (3) reliability of the few things that run unattended.

Rule: adopt proven tools; never build a custom system for a solved problem.
