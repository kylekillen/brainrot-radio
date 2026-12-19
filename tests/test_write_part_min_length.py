"""write_part must reject a cut-off reply (claude -p once returned only the tail of an answer)."""
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import write_show  # noqa: E402


def _reply(words):
    return "[BASIL] " + " ".join(["word"] * words)


def _feed(monkeypatch, replies):
    it = iter(replies)
    monkeypatch.setattr(write_show, "ask", lambda prompt: next(it))


def test_min_words_floor():
    assert write_show.min_part_words(None) == 60
    assert write_show.min_part_words(150) == 60
    assert write_show.min_part_words(650) == 260


def test_short_reply_retries_then_succeeds(monkeypatch):
    _feed(monkeypatch, [_reply(10), _reply(100)])
    assert write_show.write_part("p", 150)


def test_short_twice_fails_loudly(monkeypatch):
    _feed(monkeypatch, [_reply(10), _reply(20)])
    with pytest.raises(RuntimeError, match="too short"):
        write_show.write_part("p", 150)


def test_fraction_of_target(monkeypatch):
    _feed(monkeypatch, [_reply(200), _reply(200)])
    with pytest.raises(RuntimeError, match="too short"):
        write_show.write_part("p", 650)


def test_no_blocks_still_fails(monkeypatch):
    _feed(monkeypatch, ["nothing tagged here", "still nothing"])
    with pytest.raises(RuntimeError, match="no speaker blocks"):
        write_show.write_part("p")
