"""Search + fetch for story_research.py: ddgs (keyless search) and trafilatura (article text)."""
from __future__ import annotations

import ipaddress
import socket
from urllib.parse import urljoin, urlparse

import requests
import trafilatura
from ddgs import DDGS

UA = {"User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36"}


BACKENDS = ("auto", "yahoo")  # 2026-11-28: "auto" came back empty while yahoo answered


def web_search(query: str, n: int = 8) -> dict:
    err = None
    for backend in BACKENDS:
        try:
            hits = DDGS(timeout=15).text(query, max_results=n, backend=backend)
        except Exception as exc:  # noqa: BLE001 — try the next backend
            err = exc
            continue
        if hits:
            return {"results": [{"url": h.get("href", ""), "title": h.get("title", ""),
                                 "snippet": h.get("body", "")} for h in hits]}
    raise RuntimeError(f"all search backends failed: {err}")


def _public(url: str) -> bool:
    p = urlparse(url)
    if p.scheme not in ("http", "https") or not p.hostname:
        return False
    return all(ipaddress.ip_address(i[4][0]).is_global for i in socket.getaddrinfo(p.hostname, None))


def web_fetch(url: str, max_chars: int = 20000) -> dict:
    """Article text. Raises on refusal or HTTP error; never follows a link to this network."""
    for _ in range(5):
        if not _public(url):
            raise ValueError(f"refusing non-public url: {url}")
        r = requests.get(url, headers=UA, timeout=20, allow_redirects=False)
        if r.is_redirect:
            url = urljoin(url, r.headers["location"])
            continue
        r.raise_for_status()
        text = trafilatura.extract(r.text, include_comments=False) or ""
        return {"url": url, "text": text[:max_chars]}
    raise ValueError("too many redirects")
