"""Deterministic YouTube channel/latest/search lookup via httpx (no browser scraping).

Adapted from Line's `youtube.py`. Resolves channel handles to `UC...` IDs, reads public Atom
feeds (`/feeds/videos.xml?channel_id=...`), and extracts `ytInitialData` JSON for search results.
Only ever builds `https://www.youtube.com/watch?v=<11-char>` URLs.
"""

from __future__ import annotations

import json
import re
import xml.etree.ElementTree as ET
from difflib import SequenceMatcher
from urllib.parse import quote

import httpx

HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) TheZeroFeed",
    "Accept-Language": "en-US,en;q=0.9",
    "Cookie": "CONSENT=YES+1; SOCS=CAI",
}
CHANNEL_ID = re.compile(r'"(?:channelId|externalId|browseId)"\s*:\s*"(UC[\w-]{22})"')
CANONICAL = re.compile(r'<link rel="canonical" href="https://www\.youtube\.com/channel/(UC[\w-]{22})"')
VIDEO_ID = re.compile(r"^[\w-]{11}$")
NS = {
    "a": "http://www.w3.org/2005/Atom",
    "yt": "http://www.youtube.com/xml/schemas/2015",
    "m": "http://search.yahoo.com/mrss/",
}


async def _get(client: httpx.AsyncClient, url: str) -> str | None:
    try:
        r = await client.get(url)
        return r.text if r.status_code == 200 else None
    except httpx.HTTPError:
        return None


async def channel_id(client: httpx.AsyncClient, name: str) -> str | None:
    clean = (name or "").strip().lstrip("@")
    if not clean:
        return None
    if re.fullmatch(r"UC[\w-]{22}", clean):
        return clean
    urls = (
        f"https://www.youtube.com/@{quote(clean.replace(' ', ''))}",
        f"https://www.youtube.com/results?search_query={quote(clean)}&sp=EgIQAg%253D%253D",
    )
    for url in urls:
        html = await _get(client, url)
        if html:
            m = CANONICAL.search(html) or CHANNEL_ID.search(html)
            if m:
                return m.group(1)
    return None


def same_name(asked: str, found: str) -> bool:
    norm = lambda s: re.sub(r"[^a-z0-9]", "", (s or "").lower())  # noqa: E731
    a, f = norm(asked), norm(found)
    return bool(a and f and (a in f or f in a or SequenceMatcher(None, a, f).ratio() >= 0.72))


async def latest(name: str, count: int = 1) -> dict:
    """Return `{"channel", "channel_id", "videos": [...]}` newest first, or `{"error": ...}`."""
    async with httpx.AsyncClient(timeout=10.0, follow_redirects=True, headers=HEADERS) as client:
        cid = await channel_id(client, name)
        if not cid:
            return {"error": f"Could not find a YouTube channel called {name}."}
        feed = await _get(client, f"https://www.youtube.com/feeds/videos.xml?channel_id={cid}")
    if not feed:
        return {"error": "YouTube did not return that channel's feed right now."}
    try:
        root = ET.fromstring(feed)
    except ET.ParseError:
        return {"error": "Could not parse YouTube's video feed."}
    videos = []
    for entry in root.findall("a:entry", NS)[: max(1, min(count, 5))]:
        vid = (entry.findtext("yt:videoId", default="", namespaces=NS) or "").strip()
        if not VIDEO_ID.match(vid):
            continue
        thumb = entry.find("m:group/m:thumbnail", NS)
        videos.append(
            {
                "title": (entry.findtext("a:title", default="", namespaces=NS) or "").strip(),
                "url": f"https://www.youtube.com/watch?v={vid}",
                "video_id": vid,
                "published": (entry.findtext("a:published", default="", namespaces=NS) or "")[:10],
                "thumbnail": thumb.get("url") if thumb is not None else None,
            }
        )
    channel = (root.findtext("a:title", default=name, namespaces=NS) or name).strip()
    if not same_name(name, channel):
        return {"error": f"Closest channel was {channel}, which doesn't match {name}."}
    if not videos:
        return {"error": f"{channel} has no visible videos."}
    return {"channel": channel, "channel_id": cid, "videos": videos}


async def search(query: str, count: int = 4) -> list[dict]:
    """Return top YouTube video results for `query`, best match first."""
    q = (query or "").strip()
    if not q:
        return []
    try:
        async with httpx.AsyncClient(timeout=8.0, follow_redirects=True, headers=HEADERS) as client:
            page = await _get(client, f"https://www.youtube.com/results?search_query={quote(q)}")
    except httpx.HTTPError:
        return []
    if not page:
        return []
    at = page.find("ytInitialData")
    start = page.find("{", at) if at >= 0 else -1
    if start < 0:
        return []
    try:
        data, _ = json.JSONDecoder().raw_decode(page[start:])
    except ValueError:
        return []
    found: list[dict] = []

    def walk(node) -> None:
        if len(found) >= count:
            return
        if isinstance(node, dict):
            r = node.get("videoRenderer")
            if isinstance(r, dict) and VIDEO_ID.match(str(r.get("videoId", ""))):
                title = "".join(x.get("text", "") for x in (r.get("title") or {}).get("runs", []))
                owner = "".join(x.get("text", "") for x in (r.get("ownerText") or {}).get("runs", []))
                length = (r.get("lengthText") or {}).get("simpleText", "")
                if title:
                    found.append(
                        {
                            "video_id": r["videoId"],
                            "title": title,
                            "channel": owner,
                            "length": length,
                            "url": f"https://www.youtube.com/watch?v={r['videoId']}",
                        }
                    )
            for v in node.values():
                walk(v)
        elif isinstance(node, list):
            for v in node:
                walk(v)

    walk(data)
    return found[:count]
