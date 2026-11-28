"""spotify_feed.py and write_show.py: which episodes get summarized, and a clean script."""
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


def test_missing_transcript_is_labelled_not_invented(tmp_path):
    f = tmp_path / "e.txt"
    f.write_text("")
    p = ws.episode_prompt({"file": str(f), "show": "S", "title": "T", "description": "D", "words": 0})
    assert "No transcript is available" in p


def test_summary_prompt_builds_from_a_feed_entry(tmp_path):
    f = tmp_path / "e.txt"
    f.write_text("word " * 6000)
    p = ws.episode_prompt({"file": str(f), "show": "S", "title": "T", "description": "D", "words": 6000})
    assert "about 200 words" in p and "SHOW: S" in p
