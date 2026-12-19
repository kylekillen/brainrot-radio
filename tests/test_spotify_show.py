"""spotify_feed.py and write_show.py: which episodes get summarized, and a clean script."""
import json
import sys

import spotify_feed as sf
import write_show as ws


def _row(age="4 hours ago", length="1 hr 3 min", show="Odd Lots"):
    return sf.parse_row("/episode/abc", ["Title", show, "About it", "Episode", age, length])


def test_parse_row_reads_title_show_age_length():
    ep = _row()
    assert (ep["id"], ep["title"], ep["show"], ep["age"], ep["length"]) == (
        "abc", "Title", "Odd Lots", "4 hours ago", "1 hr 3 min")
    assert sf.parse_row("/episode/x", ["Title only"]) is None


def test_wanted_skips_finished_old_seen_and_our_own_show():
    assert sf.wanted(_row(), set())
    assert sf.wanted(_row(age="2 days ago"), set())
    assert not sf.wanted(_row(length="Finished"), set())
    assert not sf.wanted(_row(age="3 days ago"), set())
    assert not sf.wanted(_row(), {"abc"})
    assert not sf.wanted(_row(show="Killen Time Update"), set())


def test_transcript_text_keeps_headings_and_sentences():
    raw = '{"section":[{"title":{"title":"Intro"}},{"text":{"sentence":{"text":"Hello."}}},{"x":1}]}'
    assert sf.transcript_text(raw) == "[Intro]\nHello."


def test_blocks_drop_preamble_and_merge_same_speaker():
    raw = "Here you go:\n# Title\n[BASIL] One.\nmore\n[BASIL] Two.\n\n[BROOKE] **Three.**\n"
    assert ws.blocks(raw) == [("BASIL", "One. more Two."), ("BROOKE", "Three.")]


def test_blocks_accept_tag_alone_on_its_line():
    """12-06: Elsewhere failed with 'no speaker blocks' because every tag sat on its own line."""
    raw = "[BASIL]\nOne.\n\n[BROOKE]\nTwo.\nmore\n"
    assert ws.blocks(raw) == [("BASIL", "One."), ("BROOKE", "Two. more")]


def test_missing_transcript_is_skipped_not_read_from_notes(tmp_path, monkeypatch):
    """Kyle 2026-12-06: no transcript means skip the episode, never summarize its show notes."""
    empty, real = tmp_path / "e.txt", tmp_path / "r.txt"
    empty.write_text("")
    real.write_text("word " * 6000)
    eps = [{"id": "a", "file": str(empty), "show": "Empty", "title": "T", "description": "D"},
           {"id": "b", "file": str(real), "show": "Real", "title": "T", "description": "D"}]
    tmp = tmp_path / ".tmp"
    tmp.mkdir()
    (tmp / "episodes.json").write_text(json.dumps(eps))
    monkeypatch.setattr(ws, "TMP", tmp)
    monkeypatch.setattr(ws, "ROOT", tmp_path)
    prompts = []
    monkeypatch.setattr(ws, "write_part", lambda p, *_: prompts.append(p) or [("BASIL", "x")])
    monkeypatch.setattr(sys, "argv", ["write_show.py", "--script", str(tmp_path / "s.txt")])
    assert ws.main() == 0
    assert len(prompts) == 1 and "SHOW: Real" in prompts[0]
    out = json.loads((tmp / "episodes.json").read_text())
    assert not out[0].get("summarized") and out[1]["summarized"]
    assert "Empty" not in (tmp_path / "s.txt").read_text()


def test_summary_prompt_builds_from_a_feed_entry(tmp_path):
    f = tmp_path / "e.txt"
    f.write_text("word " * 6000)
    p = ws.episode_prompt({"file": str(f), "show": "S", "title": "T", "description": "D", "words": 6000})
    assert "about 200 words" in p and "SHOW: S" in p

def test_cross_posted_episode_is_covered_once():
    """Kyle 12-11: Yahoo Sports NBA carries The Kevin O'Connor Show; the 12-11 show summarized it twice."""
    yahoo = {"id": "a", "show": "Yahoo Sports NBA",
             "title": "Expansion\u2019s coming, trade buzz & NBA Cup preview with Tom Haberstroh + Draft Class with Tate Frazier | The Kevin O'Connor Show"}
    koc = {"id": "b", "show": "The Kevin O'Connor Show",
           "title": "Expansion\u2019s coming, trade buzz & NBA Cup preview with Tom Haberstroh + Draft Class with Tate Frazier"}
    other = {"id": "c", "show": "The Zach Lowe Show", "title": "Biggest NBA Stories So Far. Plus, Best Teams For AD"}
    keep, dropped = sf.dedupe([yahoo, koc, other], [])
    assert [e["id"] for e in keep] == ["a", "c"] and [e["id"] for e in dropped] == ["b"]
    keep, dropped = sf.dedupe([koc, other], [{"title": yahoo["title"], "show": yahoo["show"]}])
    assert [e["id"] for e in keep] == ["c"]


def test_different_episodes_of_one_show_are_kept():
    a = {"id": "a", "show": "Astral Codex Ten Podcast", "title": "Links For November 2026"}
    b = {"id": "b", "show": "Astral Codex Ten Podcast", "title": "Links For October 2026"}
    assert sf.dedupe([a, b], [])[0] == [a, b]


def test_only_followed_shows_are_covered():
    """Kyle 12-17: he prunes and adds subscriptions; unfollowed shows still appear on Spotify's new-episodes page."""
    followed = {"The Daily", "Odd Lots", "Killen Time Update"}
    assert sf.follows("The Daily", followed)
    assert not sf.follows("Modern Wisdom", followed)
    assert not sf.follows("Killen Time Update", followed)
    assert sf.follows("Modern Wisdom", set())  # no list read at all: don't drop everything
