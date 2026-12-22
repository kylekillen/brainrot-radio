"""substack_feed.py: only free articles, from current subscriptions, from the past day (Kyle 2026-12-22)."""
from datetime import datetime, timedelta, timezone

import spotify_feed as sf
import substack_feed as sub
import write_show as ws

NOW = datetime(2026, 12, 22, 12, 30, tzinfo=timezone.utc)
SUBS = {1: "Noahpinion", 2: "Killen Time"}


def _post(hours=5, **kw):
    when = (NOW - timedelta(hours=hours)).isoformat().replace("+00:00", "Z")
    return {"id": 9, "publication_id": 1, "audience": "everyone", "type": "newsletter",
            "wordcount": 1800, "post_date": when, **kw}


def test_only_free_recent_subscribed_articles():
    ok = lambda p, done=frozenset(): sub.wanted(p, SUBS, set(done), NOW)  # noqa: E731
    assert ok(_post()) and ok(_post(audience="only_subscribers"))
    assert not ok(_post(audience="only_paid")) and not ok(_post(audience="founding"))
    assert not ok(_post(hours=30))
    assert not ok(_post(publication_id=77)) and not ok(_post(publication_id=2))
    assert not ok(_post(type="podcast")) and not ok(_post(wordcount=327))
    assert not ok(_post(), {9})


def test_preview_stub_is_not_an_article():
    assert sub.full_text({"wordcount": 2000, "body_html": "<p>" + "word " * 350 + "</p>"}) == ""
    assert sub.full_text({"wordcount": 2000, "body_html": "<p>" + "word " * 1990 + "</p>"})


def test_article_and_its_audio_version_are_covered_once():
    assert sf.article_is_episode("Write Wedding", "\u201cWrite Wedding\u201d by Zvi")
    assert not sf.article_is_episode("Write Wedding", "Write Wedding Vows With AI")
    ep = {"id": "x", "show": "LessWrong posts by zvi", "title": "\u201cWrite Wedding\u201d by Zvi"}
    aired = [{"title": "Write Wedding", "show": "Don't Worry About the Vase", "kind": "article"}]
    assert sf.dedupe([ep], aired) == ([], [ep])


def test_lineup_says_when_substack_failed():
    assert "could not read your Substack" in ws.lineup_text(True, ["Odd Lots"], False, [])
    assert "2 from Substack: Noahpinion, Slow Boring." in ws.lineup_text(True, [], True, ["Noahpinion", "Slow Boring"])
