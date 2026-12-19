"""Zero-LLM window tiling intent parser and executor.

Handles:
- "open 4 browsers"
- "split my screen in quarters"
- "open youtube, github and maps side by side"
- "open 4 browsers, top left YouTube, top right GitHub, bottom left ChatGPT, bottom right Instagram"
- "on the top left one open YouTube" (reuses `windows_layout.LAST_TILED`)
- "move YouTube to the top right" (swaps places with the occupant)
"""

from __future__ import annotations

import asyncio
import re
import sys
from urllib.parse import quote_plus

_NUM = {
    "one": 1,
    "two": 2,
    "three": 3,
    "four": 4,
    "five": 5,
    "six": 6,
    "seven": 7,
    "eight": 8,
    "nine": 9,
    "a couple of": 2,
    "couple of": 2,
    "both": 2,
}
_N = r"(\d{1,2}|one|two|three|four|five|six|seven|eight|nine|a couple of|couple of)"
_BROWSERS = r"(?:chrome|brave|edge|firefox)"
_COUNTED = re.compile(
    rf"\b(?:open|launch|start|give me|show)\s+(?:me\s+)?{_N}\s+(?:new\s+)?(?:{_BROWSERS}\s+)?"
    rf"(?:browsers?|browser windows?|windows|tabs|{_BROWSERS}s?)\b",
    re.I,
)
_SPLIT = re.compile(rf"\bsplit (?:my |the )?screen (?:in|into) {_N}\b|\b(?:in|into) quarters\b", re.I)
_SIDE = re.compile(r"\b(?:side by side|next to each other|in (?:a )?grid|tiled?|split screen)\b", re.I)
_SITES_OPEN = re.compile(
    r"\bopen\s+(.+?)\s+(?:side by side|next to each other|in (?:a )?grid|tiled|split screen|in quarters)\b",
    re.I,
)
_WHICH = re.compile(rf"\b(?:in|on|using|with)\s+({_BROWSERS})\b|\b({_BROWSERS})\b", re.I)
_WITH_SITES = re.compile(r"\b(?:with|showing|for|of)\s+(.+)$", re.I)

_POS = re.compile(
    r"\b(top|upper|bottom|lower)[\s-]+(left|right)\b|\b(left|right)[\s-]+(top|upper|bottom|lower)\b",
    re.I,
)
_LEAD = re.compile(
    r"^(?:\s|[,:;-]|\b(?:corner|browser|window|one|side|tab|screen|quarter|part|should|will|can|please|you|"
    r"open|opens|show|shows|load|with|have|has|go to|goes to|put|display|search(?: for)?|look up|play|is|be)\b)+",
    re.I,
)
_TAIL = re.compile(r"(?:\s|[,.;:!-]|\b(?:and|then|on|in|at|the|a|for|browser|window|corner)\b)+$", re.I)
CELL = {("top", "left"): 0, ("top", "right"): 1, ("bottom", "left"): 2, ("bottom", "right"): 3}

KNOWN: dict[str, str] = {
    "youtube": "https://www.youtube.com/",
    "gmail": "https://mail.google.com/",
    "mail": "https://mail.google.com/",
    "maps": "https://maps.google.com/",
    "google maps": "https://maps.google.com/",
    "spotify": "https://open.spotify.com/",
    "whatsapp": "https://web.whatsapp.com/",
    "instagram": "https://www.instagram.com/",
    "netflix": "https://www.netflix.com/",
    "linkedin": "https://www.linkedin.com/",
    "github": "https://github.com/",
    "x": "https://x.com/",
    "twitter": "https://x.com/",
    "google": "https://www.google.com/",
    "chatgpt": "https://chatgpt.com/",
    "claude": "https://claude.ai/",
    "gemini": "https://gemini.google.com/",
    "calendar": "https://calendar.google.com/",
    "drive": "https://drive.google.com/",
    "google drive": "https://drive.google.com/",
    "docs": "https://docs.google.com/",
    "google docs": "https://docs.google.com/",
    "news": "https://news.google.com/",
    "reddit": "https://www.reddit.com/",
    "discord": "https://discord.com/app",
    "slack": "https://app.slack.com/",
    "notion": "https://www.notion.so/",
    "amazon": "https://www.amazon.com/",
    "flipkart": "https://www.flipkart.com/",
    "stackoverflow": "https://stackoverflow.com/",
    "stack overflow": "https://stackoverflow.com/",
}


def _count(word: str) -> int:
    w = word.lower().strip()
    return int(w) if w.isdigit() else _NUM.get(w, 0)


def parse_sites(chunk: str) -> list[str]:
    """Parse a comma/'and'-separated list of known site names or bare domains into URLs."""
    c = re.sub(r"\b(?:on|in|using)\s+(?:my\s+)?(?:pc|laptop|computer|desktop)\b.*$", "", chunk, flags=re.I)
    c = re.sub(rf"\b(?:in|on|using)\s+{_BROWSERS}\b", "", c, flags=re.I)
    parts = [p.strip(" .!?").lower() for p in re.split(r",|\band\b|&|\+", c) if p.strip(" .!?")]
    urls: list[str] = []
    for p in parts:
        p = re.sub(r"^(?:the|a|an|my)\s+", "", p)
        if p in KNOWN:
            urls.append(KNOWN[p])
        elif re.fullmatch(r"[\w-]+(?:\.[\w-]+)+(?:/\S*)?", p):
            urls.append(p if p.startswith("http") else f"https://{p}")
        else:
            return []
    return urls


def _target(chunk: str) -> str:
    words = _TAIL.sub("", _LEAD.sub("", chunk)).strip()
    if not words:
        return ""
    key = re.sub(r"^(?:the|a|an|my)\s+", "", words.lower())
    if key in KNOWN:
        return KNOWN[key]
    if re.fullmatch(r"[\w-]+(?:\.[\w-]+)+(?:/\S*)?", key):
        return key if key.startswith("http") else f"https://{key}"
    return words


def corners(text: str) -> dict[int, str]:
    """Parse `{grid_cell: url_or_query}` from corner-assigned phrasing."""
    out: dict[int, str] = {}
    marks = list(_POS.finditer(text))
    for i, m in enumerate(marks):
        v = m.group(1) or m.group(4) or ""
        h = m.group(2) or m.group(3) or ""
        v = "top" if v.lower() in ("top", "upper") else "bottom"
        end = marks[i + 1].start() if i + 1 < len(marks) else len(text)
        target = _target(text[m.end() : end])
        if target:
            out[CELL[(v, h.lower())]] = target
    return out


def parse(text: str) -> dict | None:
    """Return `{"count", "urls", "browser"}` when `text` asks to open tiled windows."""
    t = (text or "").strip()
    if not t or re.search(r"\b(?:phone|mobile)\b", t, re.I):
        return None
    browser = ""
    m = _WHICH.search(t)
    if m:
        browser = (m.group(1) or m.group(2) or "").lower()
    m = _COUNTED.search(t)
    cells = corners(t)
    if m and cells:
        n = max(_count(m.group(1)), 4)
        return {"count": n, "urls": [cells.get(i, "") for i in range(n)], "browser": browser}
    if m:
        n = _count(m.group(1))
        rest = t[m.end() :]
        w = _WITH_SITES.search(rest)
        urls = parse_sites(w.group(1)) if w else []
        if w and not urls and w.group(1).strip():
            return None
        total = max(n, len(urls))
        return {"count": total, "urls": urls, "browser": browser} if 1 < total <= 9 else None
    m = _SPLIT.search(t)
    if m:
        n = _count(m.group(1)) if m.group(1) else 4
        return {"count": n, "urls": [], "browser": browser} if 1 < n <= 9 else None
    m = _SITES_OPEN.search(t)
    if m and _SIDE.search(t):
        urls = parse_sites(m.group(1))
        if len(urls) >= 2:
            return {"count": len(urls), "urls": urls[:9], "browser": browser}
    return None


def _as_url(target: str) -> str:
    if not target or target.startswith(("http://", "https://")):
        return target
    return f"https://www.google.com/search?q={quote_plus(target)}"


def _short(target: str) -> str:
    for name, url in KNOWN.items():
        if url == target:
            return name.title() if len(name) > 2 else name.upper()
    return target.replace("https://", "").replace("www.", "").rstrip("/")


async def try_handle(text: str, *, live: bool = True) -> str | None:
    """Handle tiling requests & follow-ups on `LAST_TILED`; return reply or None."""
    if sys.platform != "win32":
        return None
    if re.search(r"\b(?:first|second|third|fourth|1st|2nd|3rd|4th)\s+(?:tab|window)\b", text, re.I):
        return None
    from .act import windows_layout

    cells = corners(text)
    if cells and not _COUNTED.search(text) and any(windows_layout.cell_window(i) for i in cells):
        if not live:
            return "Dry-run: would navigate tiled windows."
        done = []
        for i, target in sorted(cells.items()):
            hwnd = windows_layout.cell_window(i)
            if hwnd and await asyncio.to_thread(windows_layout.navigate, hwnd, _as_url(target)):
                done.append((i, target))
        if done:
            names = ["top left", "top right", "bottom left", "bottom right"]
            return "Done: " + ", ".join(f"{names[i]} {_short(t)}" for i, t in done) + "."
        return None

    req = parse(text)
    if not req:
        return None
    req["urls"] = [_as_url(u) for u in req["urls"]]
    if not live:
        return f"Dry-run: would open {req['count']} tiled windows."
    out = await asyncio.to_thread(
        windows_layout.open_tiled,
        req["count"],
        req["urls"] or None,
        req["browser"],
    )
    if out.get("status") == "failed":
        return str(out.get("error") or "Could not arrange windows.")
    n = int(out.get("windows", 0))
    if not n:
        return "Could not open the windows."
    if any(req["urls"]):
        shape = "in quarters" if n == 4 else "in a grid"
        return f"Done: {n} windows, each with its own page, {shape}."
    shape = {2: "side by side", 3: "in three columns", 4: "in quarters"}.get(
        n, f"in a {out.get('layout', '')} grid"
    )
    return f"Done: {n} {str(out.get('browser', 'browser')).title()} windows, {shape}."
