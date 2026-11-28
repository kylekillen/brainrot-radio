# Beat: Agents & Building With AI — FEATURED BEAT (2026-06-09)

This is the **headline beat**, sharing the front half of the show with AI/Tech.
Cover how people are actually running their agents: personalized harness
structures, CLAUDE.md / context engineering, subagents and multi-agent
orchestration, project organization, evals, MCP and tooling, dev-loop
optimization.

Frame every story through **"what can WE steal for our own multi-agent setup"** —
Kyle is building a team of delegated AIs and wants to optimize that system. Be
practitioner-level and specific: quote the actual techniques and configs, not
vibes.

**Sources:** Claude Code releases, Latent Space, Simon Willison, One Useful
Thing, AI and I, The Cognitive Revolution, No Priors, a16z, Dwarkesh, Karpathy.

**Target:** 2-3 segments, ~3500-4500 words.

## Editorial principles
- The point of this beat is for Kyle AND the hosts to LEARN how to run a better
  multi-agent system. Treat every item as "is there a technique here we should
  adopt?"
- Get concrete. "They use subagents" is useless; "they spawn one reviewer agent
  per PR with a three-gate rubric and never let it merge its own work" is the
  good version. Extract the actual mechanism — the prompt structure, the file
  layout, the orchestration pattern, the eval loop.
- Topics that belong here: harness/CLAUDE.md design, context engineering, memory
  and state outside the context window, subagent and multi-agent orchestration,
  project organization for AI work, evals and quality gates, MCP/tooling,
  delegation patterns, what's new in Claude Code and rival agent frameworks.
- When two sources describe the same practice, synthesize the strongest version
  and note who's doing it. Name names — listeners want to know whose setup to
  copy.
- Connect to how a listener running several agents could use it, in general terms only.

## Findings and changes
The research desk's top finding (`.tmp/build-pitches.md`) gets its own exchange, and
`.tmp/improvements.md` (what we changed, what we passed on) opens the show. Both are described in
the writing prompt in `generate-episode.sh`. Never ask the listener to approve or do anything.
