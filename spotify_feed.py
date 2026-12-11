#!/usr/bin/env python3
"""spotify_feed.py — the new episodes in Kyle's Spotify podcast feed, with transcripts.

Reads Spotify's "What's New > Podcast & Shows" list in the mini's signed-in Chrome, keeps
episodes from the last two days that Kyle has not finished and the show has not already
summarized, and saves each with the transcript Spotify serves for it.

Writes .tmp/episodes/*.txt and .tmp/episodes.json. `--commit` (run after publish) records
those episodes as summarized. Exits 1 loudly if Spotify cannot be read.
"""
from __future__ import annotations

import json
import re
import shutil
import sys
import time
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from pathlib import Path

ROOT = Path(__file__).resolve().parent
BROWSER_DIR = Path.home() / "claude-skills" / "browser-control" / "scripts"
TMP = ROOT / ".tmp"
OUT_DIR = TMP / "episodes"
INDEX = TMP / "episodes.json"
STATE = ROOT / "data" / "spotify-summarized.json"
AIRED = ROOT / "data" / "spotify-aired-titles.json"
DUPS = TMP / "episodes-duplicates.json"
OWN_SHOW = "Killen Time"
MAX_EPISODES = 30
SCROLLS = 16

LIST_JS = """JSON.stringify(Array.from(document.querySelectorAll('main a[href*="/episode/"]')).map(a=>{
const h=a.getAttribute('href');let n=a;
while(n.parentElement&&Array.from(n.parentElement.querySelectorAll('a[href*="/episode/"]')).every(x=>x.getAttribute('href')==h))n=n.parentElement;
return [h,n.innerText.split('\\n').filter(x=>x.trim())]}))"""

HOOK_JS = """(()=>{window.__cap={};const f=window.fetch;window.fetch=async function(...a){const r=await f.apply(this,a);
try{const u=String(a[0]&&a[0].url||a[0]);const m=u.match(/transcript-read-along\\/v2\\/episode\\/(\\w+)/);
if(m){r.clone().text().then(t=>{window.__cap[m[1]]=t})}}catch(e){}return r};})()"""

SCROLL_JS = """(()=>{for(const e of document.querySelectorAll('*')){if(e.scrollHeight>e.clientHeight+200&&
getComputedStyle(e).overflowY!='visible'&&e.querySelector('a[href*="/episode/"]'))e.scrollBy(0,700)}})()"""

CENTER_JS = """(()=>{const e=Array.from(document.querySelectorAll(%s)).find(e=>e.innerText&&e.innerText.trim()==%s);
if(!e)return null;e.scrollIntoView({block:'center'});const b=e.getBoundingClientRect();return [b.x+b.width/2,b.y+b.height/2]})()"""


def parse_row(href: str, lines: list[str]) -> dict | None:
    """One feed row: title, show, [description...], 'Episode', age, duration/progress."""
    if "Episode" not in lines:
        return None
    i = len(lines) - 1 - lines[::-1].index("Episode")
    if i < 2 or len(lines) < i + 3:
        return None
    return {"id": href.rsplit("/", 1)[-1], "title": lines[0], "show": lines[1],
            "description": " ".join(lines[2:i]), "age": lines[i + 1], "length": lines[i + 2]}


def recent(age: str) -> bool:
    return bool(re.search(r"(second|minute|hour)s? ago|^just now|^(1|2) days? ago|^(today|yesterday)", age, re.I))


def wanted(ep: dict, done: set[str]) -> bool:
    return (recent(ep["age"]) and ep["length"] != "Finished" and ep["id"] not in done
            and OWN_SHOW not in ep["show"])


def same_episode(a: dict, b: dict) -> bool:
    """One episode cross-posted to two feeds (Kyle 12-11: Yahoo Sports NBA carries The Kevin O'Connor Show).

    Titles match once punctuation is dropped and either show's name is stripped from the other's title
    ("Expansion's coming ... | The Kevin O'Connor Show" vs "Expansion's coming ...")."""
    def core(ep: dict, other: dict) -> str:
        t = _norm(ep["title"])
        for s in (_norm(ep.get("show", "")), _norm(other.get("show", ""))):
            if s and len(t) > len(s) + 15 and t.endswith(s):
                t = t[: -len(s)]
        return t

    short, long_ = sorted((core(a, b), core(b, a)), key=len)
    return len(short) >= 20 and (short == long_ or long_.startswith(short))


def dedupe(eps: list[dict], aired: list[dict]) -> tuple[list[dict], list[dict]]:
    """Drop episodes already in this list or already aired (by title); return (keep, dropped)."""
    keep, dropped = [], []
    for e in eps:
        if any(same_episode(e, k) for k in keep) or any(same_episode(e, a) for a in aired):
            dropped.append(e)
        else:
            keep.append(e)
    return keep, dropped


def transcript_text(raw: str) -> str:
    out = []
    for s in json.loads(raw).get("section", []):
        if "title" in s:
            out.append(f"\n[{s['title'].get('title', '')}]")
        elif "text" in s:
            out.append(s["text"].get("sentence", {}).get("text", ""))
    return "\n".join(x for x in out if x).strip()


def _done() -> set[str]:
    return set(json.loads(STATE.read_text())) if STATE.exists() else set()


def _aired() -> list[dict]:
    """Recently summarized episodes as {title, show}, so a cross-post on another feed is not covered twice."""
    return json.loads(AIRED.read_text()) if AIRED.exists() else []


def commit() -> int:
    if INDEX.exists():
        eps = json.loads(INDEX.read_text())
        dup_ids = json.loads(DUPS.read_text()) if DUPS.exists() else []
        ids = _done() | {e["id"] for e in eps if e.get("summarized")} | set(dup_ids)
        STATE.parent.mkdir(exist_ok=True)
        STATE.write_text(json.dumps(sorted(ids)))
        aired = _aired() + [{"title": e["title"], "show": e["show"]} for e in eps if e.get("summarized")]
        AIRED.write_text(json.dumps(aired[-400:], indent=0))
    return 0


def _click_label(c, selector: str, label: str) -> bool:
    xy = c.eval_js(CENTER_JS % (json.dumps(selector), json.dumps(label)))
    if xy:
        c.click_xy(*xy)
    return bool(xy)


def read_feed(c) -> list[dict]:
    c.goto("https://open.spotify.com/content-feed", settle=9)
    if not _click_label(c, "button,span", "Podcast & Shows"):
        raise RuntimeError("Spotify feed not available (signed out, or the page changed)")
    time.sleep(5)
    rows: dict[str, dict] = {}
    for _ in range(SCROLLS):
        for href, lines in json.loads(c.eval_js(LIST_JS) or "[]"):
            ep = parse_row(href, lines)
            if ep:
                rows.setdefault(ep["id"], ep)
        c.eval_js(SCROLL_JS)
        time.sleep(1.5)
    if not rows:
        raise RuntimeError("Spotify feed returned no episodes")
    return list(rows.values())


def read_transcript(c, ep_id: str) -> str:
    c.goto(f"https://open.spotify.com/episode/{ep_id}", settle=7)
    if not _click_label(c, "main a,main button", "Transcript"):
        return ""
    for _ in range(30):
        time.sleep(1)
        raw = c.eval_js(f"(window.__cap||{{}})[{json.dumps(ep_id)}]||null")
        if raw:
            try:
                return transcript_text(raw)
            except ValueError:
                return ""
    return ""


def _norm(s: str) -> str:
    return re.sub(r"\W+", "", s).lower()


def find_audio(ep: dict) -> str:
    """The episode's MP3 in the show's public RSS feed (found through the iTunes directory)."""
    show = ep["show"].strip('"')
    q = urllib.parse.urlencode({"media": "podcast", "limit": 5, "term": show})
    with urllib.request.urlopen(f"https://itunes.apple.com/search?{q}", timeout=20) as r:
        hits = json.load(r).get("results", [])
    for hit in hits:
        if _norm(hit.get("collectionName", "")) != _norm(show) or not hit.get("feedUrl"):
            continue
        req = urllib.request.Request(hit["feedUrl"], headers={"User-Agent": "BrainrotRadio/0.2"})
        with urllib.request.urlopen(req, timeout=30) as r:
            for item in ET.fromstring(r.read()).iter("item"):
                enclosure = item.find("enclosure")
                if enclosure is not None and _norm(item.findtext("title", "")) == _norm(ep["title"]):
                    return enclosure.get("url", "")
    return ""


def whisper_transcript(ep: dict) -> str:
    """Last resort for shows Spotify does not transcribe: local Whisper over the full audio."""
    url = find_audio(ep)
    if not url:
        return ""
    from podcast import download_episode  # noqa: PLC0415 — heavy imports only when needed
    from transcribe import cached_transcribe  # noqa: PLC0415
    mp3 = download_episode(url, ep["id"], "spotify")
    return cached_transcribe(mp3, cache_key=f"spotify-{ep['id']}") if mp3 else ""


def main() -> int:
    if "--commit" in sys.argv:
        return commit()
    sys.path.insert(0, str(BROWSER_DIR))
    from browser import CDP  # noqa: E402

    shutil.rmtree(OUT_DIR, ignore_errors=True)
    OUT_DIR.mkdir(parents=True)
    INDEX.unlink(missing_ok=True)
    c = CDP(ensure=True)  # cold-start the agent browser if it is down (12-10: down at 5:30, show lost its podcast summaries)
    try:
        c.open_tab()
        c.bring_to_front()
        c.send("Page.enable")
        c.send("Page.addScriptToEvaluateOnNewDocument", {"source": HOOK_JS})
        done = _done()
        rows = read_feed(c)
        picked, dups = dedupe([e for e in rows if wanted(e, done)], _aired())
        picked = picked[:MAX_EPISODES]
        DUPS.write_text(json.dumps([e["id"] for e in dups]))
        for e in dups:
            print(f"spotify_feed: skipping duplicate {e['show']} | {e['title'][:70]}")
        print(f"spotify_feed: {len(rows)} in feed, {len(picked)} new and unfinished")
        for n, ep in enumerate(picked, 1):
            text = ""
            for attempt in (read_transcript, read_transcript, lambda _c, _i: whisper_transcript(ep)):
                try:
                    text = attempt(c, ep["id"])
                except Exception as e:  # noqa: BLE001 — one episode must not lose the rest
                    print(f"spotify_feed: transcript failed for {ep['title']}: {e}", file=sys.stderr)
                if text:
                    break
            path = OUT_DIR / f"{n:02d}.txt"
            path.write_text(text)
            ep.update(file=str(path), words=len(text.split()))
            print(f"  {n:02d} {ep['show']} | {ep['title'][:70]} | {ep['words']} words")
    finally:
        c.close()
    INDEX.write_text(json.dumps(picked, indent=1))
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception as e:  # noqa: BLE001
        print(f"spotify_feed: FAILED: {type(e).__name__}: {e}", file=sys.stderr)
        sys.exit(1)
