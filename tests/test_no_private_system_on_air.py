#!/usr/bin/env python3
"""Regression tests for the 2026-09-24 leak: private system details on public air.

On 2026-09-24 the Build-Pitch segment read a local "check" out of
build-pitches/2026-09-24.md and put the listener's private setup on air
("observer-system had twenty-seven places that launch Claude … only eight pass
an effort level"; measured at that day's commit: 48 and 9). The number was wrong
and the setup should not have been on air at all. GUARDRAILS.md already banned
internal fleet state since 2026-06-28; these tests assert the ban is present in
the two places that actually decide what gets spoken: the writer prompt and the
QC skeptic briefs.
"""
import os

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _read(rel):
    with open(os.path.join(ROOT, rel)) as f:
        return f.read()


def test_decisions_prompt_keeps_private_details_off_the_public_feed():
    import write_show
    p = write_show.DECIDED
    assert "speak in general terms" in p
    assert "nothing about family, money or private" in p


def test_qc_coherence_skeptic_treats_private_system_as_must_fix():
    qc = _read(".claude/commands/qc-episode.md")
    agent_b = qc.split("**Agent B — Coherence Skeptic.**", 1)[1].split("**Agent C", 1)[0]
    assert "MUST-FIX" in agent_b
    assert "observer-system" in agent_b
    assert "launch sites" in agent_b
    assert "GUARDRAILS.md" in agent_b


def test_guardrails_has_the_private_setup_row():
    g = _read("GUARDRAILS.md")
    assert "private system" in g.lower() or "PRIVATE system" in g
    assert "2026-09-24" in g
