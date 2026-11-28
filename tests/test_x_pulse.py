"""x_pulse.py: trends + followed posts, appended to the topic brief."""
import os

import x_pulse


def test_trend_rows_drop_rank_ads_and_dupes():
    rows = ["1 | · | Trending | Chiefs", "Trending | Chiefs", "Ad | buy", "x Promoted", "What's happening"]
    assert x_pulse.clean_trend_rows(rows) == ["Trending | Chiefs"]


def test_build_degrades_without_sources():
    text = x_pulse.build(None, "BrowserDown", [])
    assert "unavailable this run: BrowserDown" in text and "(none this run)" in text


def test_build_respects_post_budget():
    text = x_pulse.build({"news": ["a"]}, None, ["p" * 700] * 200)
    assert len(text) < x_pulse.FOLLOW_CHARS + 3000


def test_pipeline_runs_x_pulse():
    sh = open(os.path.join(os.path.dirname(x_pulse.__file__), "generate-episode.sh")).read()
    assert "python3 x_pulse.py -o .tmp/x-pulse.md" in sh
