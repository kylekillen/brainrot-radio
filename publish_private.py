#!/usr/bin/env python3
"""Publish a report episode to Kyle's PRIVATE podcast feed (here.now-hosted).

Why this exists
---------------
`publish.py` ships to `kylekillen/killen-time-podcast` — a fully PUBLIC GitHub
repo + RSS feed listed in podcast directories. That is correct for the daily
Killen Time *news show*, but catastrophic for dispatched family/finance reports
(it would broadcast Kyle's net worth to the world, irreversibly cached).

This module is the private counterpart. It hosts a self-contained podcast on an
unguessable `*.here.now` URL:
  - a persistent store dir holds every episode mp3 + a regenerated feed.xml
  - the here.now slug is minted once and reused forever (stable feed URL)
  - the feed is marked `itunes:block = yes` so it cannot be indexed by Apple /
    podcast crawlers even if the unguessable URL ever leaked
Kyle subscribes his podcast app to the feed URL ONCE; every future report drops
a new episode into the same feed.

Drop-in compatible with publish.publish(): same signature, returns a urls dict
with at least urls["mp3"]. So `render_report.py` can swap the import and nothing
else changes.

CLI (manual publish / bootstrap):
  publish_private.py <mp3> --title "..." [--description "..."] [--artwork path]
"""
import argparse
import json
import os
import re
import shutil
import subprocess
import sys
from datetime import datetime, timezone

from feedgen.feed import FeedGenerator

# ── Config ────────────────────────────────────────────────────────
PRIVATE_FEED_DIR = os.path.expanduser("~/.observer/private-feed")
SLUG_FILE = os.path.join(PRIVATE_FEED_DIR, ".slug")
EPISODES_FILE = os.path.join(PRIVATE_FEED_DIR, "episodes.json")
HERENOW = "/opt/homebrew/bin/herenow"
HUB_PLAYER_DIR = os.path.expanduser("~/.hermes/hub/site/private/briefings")
HUB_PLAYER_URL = "https://kyles-mac-mini.tailb7cb3e.ts.net/hub/private/briefings/"
HUB_AUDIO_URL = "https://kyles-mac-mini.tailb7cb3e.ts.net/hub/private/listen/audio"
STUB_INDEX = ('<!doctype html><meta charset="utf-8">'
              '<meta name="robots" content="noindex,nofollow"><title>Not found</title>'
              '<p>Nothing here.</p>')
FFPROBE = "/opt/homebrew/bin/ffprobe"
FFMPEG = "/opt/homebrew/bin/ffmpeg"
VIDEO_EXTS = {".mp4": "video/mp4", ".m4v": "video/mp4", ".mov": "video/quicktime"}

FEED_TITLE = "Killen Time — Private Briefings"
FEED_DESC = (
    "Private audio delivery of dispatched briefings and reports for Kyle Killen. "
    "Unlisted and not for public distribution — do not share this feed URL."
)
OWNER_NAME = "Kyle Killen"
OWNER_EMAIL = "kyle.killen@gmail.com"

ANSI_RE = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]")
URL_RE = re.compile(r"https://([a-z0-9]+(?:-[a-z0-9]+)+)\.here\.now")


def log(m):
    print(f"[private-feed] {m}", file=sys.stderr, flush=True)


def _ensure_dir():
    os.makedirs(PRIVATE_FEED_DIR, exist_ok=True)


def _load_episodes() -> list:
    if os.path.exists(EPISODES_FILE):
        with open(EPISODES_FILE) as f:
            return json.load(f)
    return []


def _save_episodes(eps: list):
    with open(EPISODES_FILE, "w") as f:
        json.dump(eps, f, indent=2)


def _get_slug():
    if os.path.exists(SLUG_FILE):
        s = open(SLUG_FILE).read().strip()
        return s or None
    return None


def _save_slug(slug: str):
    with open(SLUG_FILE, "w") as f:
        f.write(slug + "\n")


def _mp3_meta(mp3_path: str) -> dict:
    size = os.path.getsize(mp3_path)
    try:
        r = subprocess.run(
            [FFPROBE, "-v", "quiet", "-show_entries", "format=duration",
             "-of", "default=noprint_wrappers=1:nokey=1", mp3_path],
            capture_output=True, text=True, timeout=15,
        )
        dur = float(r.stdout.strip() or 0)
    except Exception:
        dur = 0
    return {"size": size, "duration_secs": dur}


def _fmt_duration(secs: float) -> str:
    h = int(secs // 3600)
    m = int((secs % 3600) // 60)
    s = int(secs % 60)
    return f"{h}:{m:02d}:{s:02d}" if h else f"{m}:{s:02d}"


def _unique_mp3_name(title: str, ext: str = ".mp3", date_str: str | None = None) -> str:
    """Stable, collision-free filename for an episode file (mp3, or mp4 for video)."""
    date_str = date_str or datetime.now().strftime("%Y-%m-%d")
    slugpart = re.sub(r"[^a-z0-9]+", "-", (title or "report").lower()).strip("-")[:48].strip("-") or "report"
    base = f"{date_str}-{slugpart}{ext}"
    # de-dupe within the dir
    n, name = 1, base
    while os.path.exists(os.path.join(PRIVATE_FEED_DIR, name)):
        name = base.replace(ext, f"-{n:02d}{ext}")
        n += 1
    return name


def _store_video(src: str, dest: str, duration: float) -> str:
    """Copy a video into the store with the moov atom up front (phones start
    playing before the whole file arrives) and grab a poster frame next to it.
    Returns the poster filename. Fail loud. (Kyle 2026-12-20: explainer videos
    go to the private feed page.)"""
    r = subprocess.run([FFMPEG, "-v", "error", "-y", "-i", src, "-c", "copy",
                        "-movflags", "+faststart", dest],
                       capture_output=True, text=True, timeout=600)
    if r.returncode != 0 or not os.path.exists(dest):
        raise RuntimeError(f"ffmpeg faststart copy failed: {r.stderr[-800:]}")
    poster = os.path.splitext(dest)[0] + ".jpg"
    at = f"{min(max(duration * 0.1, 0.5), 8.0):.2f}" if duration else "1"
    r = subprocess.run([FFMPEG, "-v", "error", "-y", "-ss", at, "-i", dest,
                        "-frames:v", "1", "-vf", "scale='min(720,iw)':-2", "-q:v", "4", poster],
                       capture_output=True, text=True, timeout=120)
    if r.returncode != 0 or not os.path.exists(poster):
        raise RuntimeError(f"ffmpeg poster frame failed: {r.stderr[-800:]}")
    return os.path.basename(poster)


def _herenow_publish_or_update(slug: str | None) -> str:
    """Publish PRIVATE_FEED_DIR to here.now. If slug given -> update in place
    (stable URL). Else -> fresh publish, mint + return new slug. Fail loud."""
    if slug:
        cmd = [HERENOW, "update", slug, PRIVATE_FEED_DIR]
    else:
        cmd = [HERENOW, "publish", PRIVATE_FEED_DIR,
               "-t", FEED_TITLE, "-d", FEED_DESC]
    r = subprocess.run(cmd, capture_output=True, text=True, timeout=300)
    out = ANSI_RE.sub("", (r.stdout or "") + "\n" + (r.stderr or ""))
    if r.returncode != 0:
        raise RuntimeError(f"herenow failed (exit {r.returncode}):\n{out}")
    # The CLI exits 0 on auth failure (2026-09-08: it printed "Not logged in and
    # no claim token" and returned 0, so every post-migration report published
    # nothing while still printing an EPISODE_URL). Exit code is not evidence —
    # require the success line.
    low = out.lower()
    if "not logged in" in low or "no claim token" in low:
        raise RuntimeError(
            "herenow is not authenticated (exit 0 but refused to upload). "
            "Restore ~/.herenow/config.json — a backup key lives at "
            f"~/.observer/secrets/herenow-apikey.\n{out}")
    if slug:
        if "successfully updated" not in low and "updated!" not in low:
            raise RuntimeError(f"herenow update did not report success:\n{out}")
        return slug
    m = URL_RE.search(out)
    if not m:
        raise RuntimeError(f"could not parse here.now slug from output:\n{out}")
    return m.group(1)


def _verify_live(url: str, attempts: int = 5, delay: float = 4.0) -> None:
    """Confirm the freshly pushed episode is actually fetchable. Fail loud —
    an EPISODE_URL that 404s is worse than an error, because it reads as shipped."""
    import time
    import urllib.request
    import urllib.error

    last = None
    for i in range(attempts):
        # Ranged GET, not HEAD — the here.now edge answers HEAD with 403.
        # ...and it 403s the default Python-urllib UA, so send a podcast-client one.
        req = urllib.request.Request(url, headers={
            "Range": "bytes=0-0",
            "User-Agent": "KillenTime-private-feed-verify/1.0",
        })
        try:
            with urllib.request.urlopen(req, timeout=30) as r:
                if r.status in (200, 206):
                    log(f"verified live: {url}")
                    return
                last = f"HTTP {r.status}"
        except urllib.error.HTTPError as e:
            last = f"HTTP {e.code}"
        except Exception as e:  # noqa: BLE001 - network flake, retry
            last = str(e)
        if i < attempts - 1:
            time.sleep(delay)
    raise RuntimeError(f"published but NOT live after {attempts} checks ({last}): {url}")


def _build_feed(base_url: str, episodes: list, has_artwork: bool) -> str:
    fg = FeedGenerator()
    fg.load_extension("podcast")
    page = base_url + "/"
    fg.title(FEED_TITLE)
    fg.link(href=page, rel="alternate")
    fg.description(FEED_DESC)
    fg.language("en-us")
    fg.podcast.itunes_author(OWNER_NAME)
    fg.podcast.itunes_owner(name=OWNER_NAME, email=OWNER_EMAIL)
    fg.podcast.itunes_explicit("no")
    # CRITICAL: block listing/indexing of this feed in podcast directories.
    fg.podcast.itunes_block(True)
    fg.podcast.itunes_category("News")
    art_url = f"{base_url}/artwork.jpg" if has_artwork else None
    if art_url:
        fg.podcast.itunes_image(art_url)
        fg.image(url=art_url, title=FEED_TITLE, link=page)

    for ep in sorted(episodes, key=lambda e: e["published"], reverse=True):
        mp3_url = f"{base_url}/{ep['mp3_name']}"
        fe = fg.add_entry()
        fe.id(mp3_url)
        fe.title(ep["title"])
        fe.description(ep.get("description") or ep["title"])
        fe.published(ep["published"])
        fe.enclosure(mp3_url, str(ep["size"]), ep.get("media_type") or "audio/mpeg")
        if ep.get("duration"):
            fe.podcast.itunes_duration(ep["duration"])
        fe.podcast.itunes_explicit("no")
        fe.podcast.itunes_block(True)
        if art_url:
            fe.podcast.itunes_image(art_url)
    return fg.rss_str(pretty=True).decode("utf-8")


def _build_index(base_url: str, episodes: list) -> str:
    """Hub player page, built with the shared hub design kit (~/.hermes/hub/kit.py, Kyle 2026-12-07)."""
    import sys as _sys
    _sys.path.insert(0, os.path.expanduser("~/.hermes/hub"))
    import kit  # noqa: E402
    rows = []
    for ep in sorted(episodes, key=lambda e: e["published"], reverse=True):
        mp3_url = f"{base_url}/{ep['mp3_name']}"
        when = ep["published"][:10]
        if (ep.get("media_type") or "").startswith("video/"):
            poster = f' poster="{base_url}/{ep["poster"]}"' if ep.get("poster") else ""
            player = (f'<video controls playsinline preload="none"{poster} src="{mp3_url}" '
                      f'style="width:100%;max-height:70vh;background:#000;border-radius:8px"></video>')
        else:
            player = f'<audio controls preload="none" src="{mp3_url}"></audio>'
        rows.append(
            f'<div class="kh-card"><h3 style="margin:0 0 2px">{ep["title"]}</h3>'
            f'<div class="kh-meta">{when} · {ep.get("duration","")}</div>'
            + player +
            f'<p class="kh-meta" style="margin:8px 0 0">{ep.get("description","")}</p></div>'
        )
    feed_url = f"{base_url}/feed.xml"
    body = (f'<h1>Private Briefings</h1><p class="kh-lede">Private &amp; unlisted. Don\'t share this URL.</p>'
            f'<div class="kh-note">📡 <b>Subscribe in your podcast app</b>: add this feed URL<br>'
            f'<code>{feed_url}</code></div>'
            f'<div class="kh-eyebrow">{len(episodes)} episodes</div>{"".join(rows)}')
    return kit.page(FEED_TITLE, body, bar_title="Private Briefings",
                    extra_head='<meta name="robots" content="noindex,nofollow">')


def publish(mp3_path: str, title: str = None, description: str = None,
            artwork_path: str = None, published: str | None = None):
    """Add an episode to Kyle's private here.now-hosted podcast feed.

    Accepts an mp3 OR a video (mp4/m4v/mov): a video becomes a video episode
    (enclosure video/mp4, poster frame, inline player on the hub listen page).
    `published` (ISO-8601, optional) backdates a backfilled episode.

    Drop-in compatible with publish.publish(). Returns:
      {"mp3": <episode mp3 url>, "feed": <rss url>, "page": <landing url>}
    Raises on any failure (fail loud — never silently no-op).
    """
    mp3_path = os.path.abspath(mp3_path)
    if not (os.path.exists(mp3_path) and os.path.getsize(mp3_path) > 500):
        raise RuntimeError(f"mp3 missing/empty: {mp3_path}")
    _ensure_dir()

    if not title:
        title = f"Briefing — {datetime.now().strftime('%Y-%m-%d')}"
    if not description:
        description = title

    # Copy artwork into the store (once).
    art_dest = os.path.join(PRIVATE_FEED_DIR, "artwork.jpg")
    if artwork_path and os.path.exists(artwork_path) and not os.path.exists(art_dest):
        shutil.copy2(artwork_path, art_dest)
    has_artwork = os.path.exists(art_dest)

    if published:
        pub_dt = datetime.fromisoformat(published)
        if pub_dt.tzinfo is None:
            pub_dt = pub_dt.astimezone()  # naive = mini local time
        pub_iso = pub_dt.astimezone(timezone.utc).isoformat()
    else:
        pub_dt, pub_iso = None, datetime.now(timezone.utc).isoformat()

    # Copy the media into the persistent store. The key stays "mp3_name" for
    # every consumer; for a video episode it holds the .mp4 name.
    media_type = VIDEO_EXTS.get(os.path.splitext(mp3_path)[1].lower())
    date_str = pub_dt.astimezone().strftime("%Y-%m-%d") if pub_dt else None
    meta = _mp3_meta(mp3_path)
    entry = {"title": title, "description": description}
    if media_type:
        mp3_name = _unique_mp3_name(title, ".mp4", date_str)
        dest = os.path.join(PRIVATE_FEED_DIR, mp3_name)
        entry["poster"] = _store_video(mp3_path, dest, meta["duration_secs"])
        entry["media_type"] = "video/mp4"
        size = os.path.getsize(dest)
    else:
        mp3_name = _unique_mp3_name(title, ".mp3", date_str)
        shutil.copy2(mp3_path, os.path.join(PRIVATE_FEED_DIR, mp3_name))
        size = meta["size"]
    entry.update({
        "mp3_name": mp3_name,
        "size": size,
        "duration": _fmt_duration(meta["duration_secs"]),
        "published": pub_iso,
    })

    episodes = _load_episodes()
    episodes.append(entry)
    _save_episodes(episodes)

    # Kyle 2026-12-10: "These are actually private briefings, so if you have a
    # private way to access them, we don't need the public feed." Audio is now
    # served only from the mini over Tailscale (hub /private/listen/audio/ ->
    # this store dir); the here.now copy was taken down. Set
    # PRIVATE_FEED_HERENOW=1 to restore the old public-link push.
    if os.environ.get("PRIVATE_FEED_HERENOW") != "1":
        base_url = HUB_AUDIO_URL
        with open(os.path.join(PRIVATE_FEED_DIR, "feed.xml"), "w") as f:
            f.write(_build_feed(base_url, episodes, has_artwork))
        os.makedirs(HUB_PLAYER_DIR, exist_ok=True)
        with open(os.path.join(HUB_PLAYER_DIR, "index.html"), "w") as f:
            f.write(_build_index(base_url, episodes))
        _verify_live(f"{base_url}/{mp3_name}")
        log(f"done (tailnet only). page={HUB_PLAYER_URL}")
        return {"mp3": f"{base_url}/{mp3_name}", "feed": f"{base_url}/feed.xml", "page": HUB_PLAYER_URL}

    # Mint the slug on first ever publish (need it to build absolute URLs).
    slug = _get_slug()
    if not slug:
        log("no slug yet — bootstrapping here.now publish to mint stable URL")
        slug = _herenow_publish_or_update(None)
        _save_slug(slug)
        log(f"minted slug: {slug}")

    base_url = f"https://{slug}.here.now"
    # Write feed.xml + index.html with absolute URLs, then push.
    with open(os.path.join(PRIVATE_FEED_DIR, "feed.xml"), "w") as f:
        f.write(_build_feed(base_url, episodes, has_artwork))
    # Player page lives ONLY on Kyle's Tailscale hub (Kyle, 2026-12-06: money
    # pages off the open web). here.now keeps feed.xml + mp3s for podcast apps;
    # its root gets a blank stub so the episode list isn't readable by link.
    os.makedirs(HUB_PLAYER_DIR, exist_ok=True)
    with open(os.path.join(HUB_PLAYER_DIR, "index.html"), "w") as f:
        f.write(_build_index(base_url, episodes))
    with open(os.path.join(PRIVATE_FEED_DIR, "index.html"), "w") as f:
        f.write(STUB_INDEX)

    log(f"pushing {len(episodes)} episode(s) to {base_url}")
    _herenow_publish_or_update(slug)  # update in place — stable URL
    _verify_live(f"{base_url}/{mp3_name}")

    urls = {
        "mp3": f"{base_url}/{mp3_name}",
        "feed": f"{base_url}/feed.xml",
        "page": HUB_PLAYER_URL,
    }
    log(f"done. feed={urls['feed']}")
    return urls


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description="Publish to Kyle's PRIVATE podcast feed")
    ap.add_argument("mp3", help="Path to an MP3, or an MP4 explainer video")
    ap.add_argument("--title")
    ap.add_argument("--description")
    ap.add_argument("--artwork")
    ap.add_argument("--published", help="ISO date/time to backdate a backfilled episode")
    a = ap.parse_args()
    out = publish(a.mp3, a.title, a.description, a.artwork, a.published)
    print(json.dumps(out, indent=2))
