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
SHOWS = ROOT / "data" / "spotify-shows.json"   # {show name: RSS feed url or ""}, learned from the Spotify feed
RSS_HOURS = 30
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


def _feed_url(show: str) -> str:
    q = urllib.parse.urlencode({"media": "podcast", "limit": 5, "term": show.strip('"')})
    with urllib.request.urlopen(f"https://itunes.apple.com/search?{q}", timeout=20) as r:
        for hit in json.load(r).get("results", []):
            if _norm(hit.get("collectionName", "")) == _norm(show.strip('"')) and hit.get("feedUrl"):
                return hit["feedUrl"]
    return ""


def learn_shows(rows: list[dict]) -> dict:
    """Every show seen in Kyle's Spotify feed, with its public RSS url (looked up once)."""
    shows = json.loads(SHOWS.read_text()) if SHOWS.exists() else {}
    for e in rows:
        name = e["show"]
        if OWN_SHOW in name or shows.get(name):
            continue
        try:
            shows[name] = _feed_url(name)
        except Exception:  # noqa: BLE001 — retried next run
            shows[name] = ""
    SHOWS.parent.mkdir(exist_ok=True)
    SHOWS.write_text(json.dumps(shows, indent=1, sort_keys=True))
    return shows


def _rss_recent(show: str, url: str, since: float) -> list[dict]:
    from email.utils import parsedate_to_datetime  # noqa: PLC0415
    req = urllib.request.Request(url, headers={"User-Agent": "BrainrotRadio/0.2"})
    with urllib.request.urlopen(req, timeout=25) as r:
        root = ET.fromstring(r.read())
    out = []
    for item in root.iter("item"):
        enc = item.find("enclosure")
        try:
            t = parsedate_to_datetime(item.findtext("pubDate", "")).timestamp()
        except Exception:  # noqa: BLE001
            continue
        if enc is None or t < since or not enc.get("url"):
            continue
        guid = item.findtext("guid") or enc.get("url")
        out.append({"id": "rss-" + re.sub(r"\W+", "", guid)[-40:], "title": item.findtext("title", "").strip(),
                    "show": show, "description": "", "age": "rss", "length": "", "audio": enc.get("url"),
                    "link": item.findtext("link") or "", "published": t})
    return out


def rss_episodes(shows: dict, hours: float = RSS_HOURS) -> list[dict]:
    """Episodes the shows themselves published in the last `hours`, newest first.

    Kyle 12-15: coverage felt a day behind. Spotify's feed page lags the shows' own releases by hours
    (The Daily posted 3:45am MT Mon; Spotify still showed Sunday's at the 5:30 run), so the RSS feeds fill the gap."""
    from concurrent.futures import ThreadPoolExecutor  # noqa: PLC0415
    since = time.time() - hours * 3600

    def one(kv):
        try:
            return _rss_recent(kv[0], kv[1], since)
        except Exception as e:  # noqa: BLE001
            print(f"spotify_feed: rss failed for {kv[0]}: {e}", file=sys.stderr)
            return []
    with ThreadPoolExecutor(8) as pool:
        eps = [e for lst in pool.map(one, [kv for kv in shows.items() if kv[1]]) for e in lst]
    return sorted(eps, key=lambda e: -e["published"])


def whisper_transcript(ep: dict) -> str:
    """Last resort for shows Spotify does not transcribe: local Whisper over the full audio."""
    url = ep.get("audio") or find_audio(ep)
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
        try:
            extra = [e for e in rss_episodes(learn_shows(rows)) if e["id"] not in done
                     and not any(same_episode(e, r) for r in rows)]
        except Exception as e:  # noqa: BLE001 — the Spotify list alone still makes a show
            print(f"spotify_feed: rss sweep failed: {e}", file=sys.stderr)
            extra = []
        print(f"spotify_feed: {len(extra)} newer on the shows' own feeds than on Spotify")
        picked, dups = dedupe([e for e in rows if wanted(e, done)] + extra, _aired())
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
