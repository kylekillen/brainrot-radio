"""Pause detection for live dictation (code-voice/dictate_realtime.py). Needs numpy+websockets,
so it runs under the Cohere venv: ~/.local/share/codevoice-cohere/bin/python -m pytest tests/test_dictate_realtime.py
"""
import sys
from pathlib import Path

import pytest

np = pytest.importorskip("numpy")
pytest.importorskip("websockets")
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "code-voice"))
import dictate_realtime as rt  # noqa: E402


def tone(secs, amp=4000):
    t = np.arange(int(secs * rt.RATE)) / rt.RATE
    return (amp * np.sin(2 * np.pi * 220 * t)).astype("<i2")


def quiet(secs):
    return (np.random.default_rng(0).normal(0, 30, int(secs * rt.RATE))).astype("<i2")


def session_with(pcm):
    s = rt.Session(ws=None)
    s.pcm += pcm.tobytes()
    return s


def test_cuts_inside_a_pause_after_speech():
    s = session_with(np.concatenate([tone(2.0), quiet(0.6), tone(1.0)]))
    end = s.find_cut(s.tail())
    assert end is not None and 2.0 * rt.RATE < end < 2.6 * rt.RATE


def test_keeps_listening_mid_word():
    s = session_with(tone(3.0))
    assert s.find_cut(s.tail()) is None


def test_long_stretch_without_pause_is_cut():
    s = session_with(tone(rt.MAX_SEG_S + 1))
    assert s.find_cut(s.tail()) is not None


def test_silence_is_skipped_not_transcribed():
    s = session_with(quiet(4.0))
    assert s.find_cut(s.tail()) is None
    assert s.cut > 0  # the quiet stretch was stepped over
