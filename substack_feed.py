#!/usr/bin/env python3
"""substack_feed.py — free articles from Kyle's Substack subscriptions, past day only (Kyle 2026-12-22).

Reads his signed-in Substack inbox through the agent browser: the real subscription list, then the
inbox newest first. Kept: posts from publications he subscribes to now, free to read, published in
the last WINDOW_HOURS, not summarized before, and not already covered as a podcast. Anything older
is never caught up on.

    substack_feed.py            write .tmp/articles.json and .tmp/substack-articles/NN.txt
    substack_feed.py --commit   after publishing: remember what was summarized
"""
from __future__ import annotations

import json
import shutil
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

from spotify_feed import AIRED, BROWSER_DIR, _aired, _norm, article_is_episode
from substack import strip_html_full

ROOT = Path(__file__).resolve().parent
TMP = ROOT / ".tmp"
OUT_DIR = TMP / "substack-articles"
INDEX = TMP / "articles.json"
EPISODES = TMP / "episodes.json"
STATE = ROOT / "data" / "substack-summarized.json"
WINDOW_HOURS = 26  # a day, plus slack so a late run leaves no gap; STATE stops repeats
MIN_WORDS = 400    # below this it is an open thread, a link or a note
MAX_PAGES = 10
MAX_ARTICLES = 15
OWN = {"killentime"}
FREE = {"everyone", "only_subscribers"}  # only_subscribers = free sign-up; only_paid/founding = paywall


def posted(post: dict) -> datetime:
    return datetime.fromisoformat(post["post_date"].replace("Z", "+00:00"))


def wanted(post: dict, subscribed: dict[int, str], done: set[int], now: datetime) -> bool:
    name = subscribed.get(post["publication_id"])
    return (name is not None and _norm(name) not in OWN and post.get("audience") in FREE
            and post.get("type") == "newsletter"  # audio/video posts belong to the podcast feed
            and post["id"] not in done and (post.get("wordcount") or 0) >= MIN_WORDS
            and now - timedelta(hours=WINDOW_HOURS) <= posted(post) <= now)


def full_text(post: dict) -> str:
    """The article, or "" when the body is much shorter than the post claims (a preview stub)."""
    text = strip_html_full(post.get("body_html") or "")
    n = len(text.split())
    return text if n >= max(MIN_WORDS * 0.7, 0.6 * (post.get("wordcount") or 0)) else ""


def _get(c, path: str) -> dict:
    js = ("(async()=>{const r=await fetch(%s);return JSON.stringify([r.status,await r.text()])})()"
          % json.dumps(path))
    r = c.send("Runtime.evaluate", {"expression": js, "awaitPromise": True, "returnByValue": True})
    status, body = json.loads(r["result"]["value"])
    if status != 200:
        raise RuntimeError(f"Substack {path.split('?')[0]} returned {status} (signed out?)")
    return json.loads(body)


def read_inbox(c, since: datetime) -> list[dict]:
    posts: dict[int, dict] = {}
    cursor = ""
    for _ in range(MAX_PAGES):
        d = _get(c, "/api/v1/reader/posts?limit=20" + (f"&cursor={cursor}" if cursor else ""))
        fresh = [p for p in d["posts"] if p["id"] not in posts]
        posts.update({p["id"]: p for p in fresh})
        cursor = d.get("cursor") or ""
        if not fresh or not d.get("more") or not cursor or min(map(posted, d["posts"])) < since:
            break
        time.sleep(1)
    else:
        print("substack_feed: WARNING inbox page limit hit before the window's start", file=sys.stderr)
    return list(posts.values())


def _done() -> set[int]:
    return set(json.loads(STATE.read_text())) if STATE.exists() else set()


def commit() -> int:
    if not INDEX.exists():
        return 0
    used = [a for a in json.loads(INDEX.read_text()) if a.get("summarized")]
    STATE.parent.mkdir(exist_ok=True)
    STATE.write_text(json.dumps(sorted(_done() | {a["id"] for a in used})))
    # So the audio version of the same article (LessWrong posts by zvi) is not covered a day later.
    known = {(a["title"], a["show"]) for a in _aired()}
    new = [{"title": a["title"], "show": a["show"], "kind": "article"} for a in used
           if (a["title"], a["show"]) not in known]
    AIRED.write_text(json.dumps((_aired() + new)[-400:], indent=0))
    return 0


def main() -> int:
    if "--commit" in sys.argv:
        return commit()
    sys.path.insert(0, str(BROWSER_DIR))
    from browser import CDP  # noqa: E402

    shutil.rmtree(OUT_DIR, ignore_errors=True)
    OUT_DIR.mkdir(parents=True)
    INDEX.unlink(missing_ok=True)
    now = datetime.now(timezone.utc)
    episodes = [e for e in (json.loads(EPISODES.read_text()) if EPISODES.exists() else [])
                if e.get("words", 0) >= 300] + _aired()
    out = []
    c = CDP(ensure=True)
    try:
        c.open_tab()
        c.goto("https://substack.com/inbox", settle=7)
        subs = {p["id"]: p["name"].strip() for p in _get(c, "/api/v1/subscriptions/page_v2")["publications"]}
        if not subs:
            raise RuntimeError("Substack returned no subscriptions (signed out?)")
        inbox = read_inbox(c, now - timedelta(hours=WINDOW_HOURS))
        picked = sorted((p for p in inbox if wanted(p, subs, _done(), now)), key=posted, reverse=True)
        print(f"substack_feed: {len(subs)} subscriptions, {len(inbox)} inbox posts read, {len(picked)} free and new")
        for p in picked:
            show = subs[p["publication_id"]]
            if any(article_is_episode(p["title"], e["title"]) for e in episodes):
                print(f"substack_feed: already a podcast, skipped {show} | {p['title'][:70]}")
                continue
            if len(out) == MAX_ARTICLES:
                print(f"substack_feed: WARNING over {MAX_ARTICLES} articles, left out {show} | {p['title'][:70]}")
                continue
            try:
                d = _get(c, f"/api/v1/posts/by-id/{p['id']}")
                text = full_text(d.get("post", d))
            except (RuntimeError, ValueError, KeyError) as e:
                print(f"substack_feed: could not read {p['title']}: {e}", file=sys.stderr)
                continue
            if not text:
                print(f"substack_feed: only a preview, skipped {show} | {p['title'][:70]}")
                continue
            path = OUT_DIR / f"{len(out) + 1:02d}.txt"
            path.write_text(text)
            out.append({"id": p["id"], "show": show, "title": p["title"], "file": str(path),
                        "description": p.get("subtitle") or "", "link": p.get("canonical_url") or "",
                        "author": ", ".join(b.get("name", "") for b in p.get("publishedBylines") or []),
                        "words": len(text.split())})
            print(f"  {len(out):02d} {show} | {p['title'][:70]} | {out[-1]['words']} words")
            time.sleep(1)
    finally:
        c.close()
    INDEX.write_text(json.dumps(out, indent=1))
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception as e:  # noqa: BLE001 — the show goes out without Substack, and says so
        print(f"substack_feed: FAILED: {type(e).__name__}: {e}", file=sys.stderr)
        sys.exit(1)
