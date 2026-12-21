"""Zero-LLM chained command router, compound LLM splitter, and smart desktop actions.

Adapted from Line's `chain.py`, `multi.py`, and `instant.py` for TheZero:
- Splits chained spoken commands ("open YouTube, GitHub and Maps, open calculator and do 30 plus 44").
- Handles "in the first tab ..., in the second tab ..." and corner-placed opens.
- Tiles websites and installed apps together cleanly in requested order (via `windows_layout`).
- Launches Win32 + UWP/Store apps via `app_launch` (`Get-StartApps` cache).
- Handles spoken Calculator math, local files, YouTube channels/latest/search, Maps directions,
  safe Notepad typing (blank-tab guard), media keys (pause/mute/fullscreen), and window swaps.
- Falls back to two-stage coarse-to-fine `screen_click` for deictic clicks ("click the first video").
- Falls back to a single-call compound LLM splitter (`split_compound`) with hallucination guard
  (`_asked_for`) when a multi-part sentence mixes open + act commands.
- Uses `asyncio.timeout(...)` everywhere (never `asyncio.wait_for`).
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
import sys
import time
from typing import Any, Callable
from urllib.parse import quote_plus, urlsplit

from . import tile_intent, youtube
from .act import app_launch, screen_click, windows_layout
from .recent_names import RecentNames
from .types import Message

log = logging.getLogger("thezero.chainer")

WAKE = re.compile(
    r"^\s*(?:(?:hey|hi|hello|ok|okay|yo|hai|hay)[\s,.!]*(?:the\s*zero|zero|thezero)\b|thezero\s*,)[,.!:\s]*",
    re.I,
)
_VERB = r"(?:open|launch|start|play|search|look up|look for|go to|take me to|show me|bring up|find|google|move|put|place|snap|type|write|calculate|compute)"
_SPLIT = re.compile(
    r"\s*(?:[,;]\s*(?:and\s+then\s+|and\s+|then\s+|next\s+)?|\b(?:and then|and also|and next|and after that|after that|"
    rf"afterwards|then|next|also|and)\b[\s,]*)(?=\b{_VERB}\b)",
    re.I,
)
_OPEN = re.compile(r"^(?:please\s+)?(?:open|launch|start|bring up|go to|take me to|show me)\s+(?:up\s+)?(.+)$", re.I)
_PLAY = re.compile(r"^(?:please\s+)?play\s+(.+?)(?:\s+(?:on|in)\s+(youtube|spotify))?$", re.I)
_SEARCH = re.compile(
    r"^(?:please\s+)?(?:search|look up|look for|find|google)\s+(?:for\s+)?(.+?)"
    r"(?:\s+(?:on|in)\s+(youtube|google|maps|google maps|amazon|flipkart|spotify|github))?$",
    re.I,
)
_MOVE = re.compile(
    r"^(?:please\s+)?(?:move|put|place|snap|shift|send|drag|keep)\s+(?:the\s+|my\s+)?(.+?)"
    r"\s+(?:window\s+)?(?:to|in|into|on|at)\s+(?:the\s+)?(.+)$",
    re.I,
)
_OPEN_AT = re.compile(
    r"^(open|launch|start)\s+(.+?)\s+(?:on|at|in|to)\s+(?:the\s+)?"
    r"((?:top|bottom|upper|lower)[\s-]*(?:left|right)|(?:left|right)[\s-]*(?:top|bottom|upper|lower)|left|right)"
    r"(?:\s+(?:corner|side|quarter|half))?$",
    re.I,
)
_TAB = re.compile(
    r"\b(?:in|on|at)\s+(?:the\s+)?(?:first|1st|second|2nd|third|3rd|fourth|4th|fifth|5th|sixth|6th|next|last|other)"
    r"\s+(?:tab|window|corner|one)\b[\s,:]*",
    re.I,
)
_CORNER_END = re.compile(
    r"[\s,]+(?:on|at|in|to)\s+(?:the\s+)?"
    r"((?:top|bottom|upper|lower)[\s-]*(?:left|right)|(?:left|right)[\s-]*(?:top|bottom|upper|lower)|left|right)"
    r"(?:\s+(?:corner|side|quarter|half))?[\s.,;]*$",
    re.I,
)
_CALC_OPEN = re.compile(
    r"^\s*(?:please\s+)?(?:open|launch|start)\s+(?:the\s+|my\s+)?calculator(?:\s+app)?\s*(?:,|and|then)\s*(.+)$",
    re.I,
)
_MATH_VERB = re.compile(
    r"^\s*(?:and\s+|then\s+)?(?:please\s+)?(?:search|calculate|compute|type|do|work out|enter|put|find|"
    r"what(?:'s| is)|how much is)\s+(?:for\s+|in\s+)?(.+?)\s*(?:(?:in|on|using)\s+(?:the\s+)?calculator)?[?.!]*\s*$",
    re.I,
)
_TYPE_INTO = re.compile(
    r"^(?:type|write|enter)\s+(.+?)\s+(?:in|into|on|inside)\s+(?:the\s+|my\s+)?([a-z][\w .+-]{1,30}?)(?:\s+app)?$",
    re.I,
)
_OPEN_FILE = re.compile(
    r"^(?:open|show(?: me)?)\s+(?:my\s+|the\s+)?(.+?)\s+(?:file|document|doc|pdf|sheet|spreadsheet|notes?|presentation|deck)$",
    re.I,
)
_CHANNEL = re.compile(
    r"^(?:open youtube and\s+)?(?:open|go to|show(?: me)?|take me to)\s+(?:the\s+)?"
    r"(?:youtube\s+channel\s+(?:of|for)\s+(?P<a>.+)|(?P<b>.+?)(?:'s|s')?\s+(?:youtube\s+)?channel)"
    r"(?:\s+on youtube)?$",
    re.I,
)
_LATEST = re.compile(
    r"^(?:open|play|show(?: me)?|click(?: on)?|watch|put on)\s+(?:the\s+)?(?:(?P<a>.+?)(?:'s|s')\s+"
    r"(?:latest|newest|last|most recent|recent|new)\s+video|(?:latest|newest|last|most recent|recent|new)"
    r"\s+video\s+(?:of|by|from)\s+(?P<b>.+?))(?:\s+on youtube)?$",
    re.I,
)
_NAMED_VIDEO = re.compile(
    r"^(?:play|watch|open|show(?: me)?|put on)\s+(?:the\s+|his\s+|her\s+|their\s+)?(.+?)\s+video"
    r"(?:\s+(?:by|from|of|on)\s+(.+?))?(?:\s+on youtube)?$",
    re.I,
)
_ON_SCREEN_WORDS = re.compile(
    r"\b(?:video|videos|channel|link|result|short|shorts|post|thumbnail|playlist|button|tab|comment|"
    r"profile|folder|file|repo|repository|menu|option|item|section|card|article|story|image|photo|"
    r"this|that|it|one|first|second|third|fourth|fifth|last|next|top)\b",
    re.I,
)
_SCREEN_VERB = re.compile(r"^(?:click|tap|open|play|watch|select|choose|pick|go (?:to|into)|show me)\b(?: on)?\s*(.*)$", re.I)

_SITE_WORDS = r"(?:google\s+maps|maps|youtube|google|amazon|flipkart|spotify|github)"
_NEW_TAB = re.compile(r"^(?:please\s+)?(?:(?:open|launch|start)\s+)?(?:a\s+|an\s+|one\s+)?(?:new|another)\s+tab$", re.I)
_BROWSER_OPEN = frozenset({"chrome", "google chrome", "brave", "edge", "microsoft edge", "firefox"})

SEARCH_URL: dict[str, str] = {
    "youtube": "https://www.youtube.com/results?search_query={q}",
    "google": "https://www.google.com/search?q={q}",
    "maps": "https://www.google.com/maps/search/{q}",
    "google maps": "https://www.google.com/maps/search/{q}",
    "amazon": "https://www.amazon.com/s?k={q}",
    "flipkart": "https://www.flipkart.com/search?q={q}",
    "spotify": "https://open.spotify.com/search/{q}",
    "github": "https://github.com/search?q={q}",
}

PREFER_APP = frozenset({"whatsapp", "spotify", "chatgpt", "claude", "netflix", "discord", "slack"})

_NICE = {
    "youtube": "YouTube",
    "github": "GitHub",
    "chatgpt": "ChatGPT",
    "linkedin": "LinkedIn",
    "whatsapp": "WhatsApp",
    "gmail": "Gmail",
    "maps": "Maps",
    "x": "X",
    "vs code": "VS Code",
    "premiere pro": "Premiere Pro",
    "premiere": "Premiere Pro",
    "capcut": "CapCut",
}

_MEDIA_RULES: list[tuple[str, str, tuple]] = [
    (r"(?:scroll |go )?(?:to the )?(?:very )?top", "Back to the top", ("keys", ("ctrl", "home"))),
    (r"(?:scroll |go )?(?:to the )?(?:very )?bottom", "To the bottom", ("keys", ("ctrl", "end"))),
    (r"reset (?:the )?zoom", "Resetting zoom", ("keys", ("ctrl", "zero"))),
    (r"(?:pause|play|resume)(?: (?:the|this|it))?(?: video)?", "Play / pause", ("video", "k")),
    (
        r"(?:un)?mute(?: (?:it|the video|video|youtube|the youtube(?: video)?|the sound|sound|the audio|audio|this video|that video))?",
        "Mute",
        ("video", "m"),
    ),
    (r"full ?screen", "Full screen", ("video", "f")),
]

_JOINERS = re.compile(r"\b(?:and|also|then|after that|plus)\b|,|;", re.I)
_COMPOUND_VERBS = re.compile(
    r"\b(?:route|navigate|mute|open|launch|start|play|watch|search|show|find|type|write|use|do|calculate|compute|"
    r"click|scroll|move|put|go|pause|close|maximi[sz]e|minimi[sz]e)\b",
    re.I,
)

_COMPOUND_PROMPT = """Split what the user said into separate short commands for a Windows desktop assistant, in the order they said them.
Rules:
- Each command stands alone: name the app or site in it ("type 35*44 in Calculator", not "type it there").
- Keep the user's names and words (people, videos, places). Fix obvious speech-to-text slips only.
- Use these shapes when they fit: "open <site or app>", "open <name>'s YouTube channel", "search <words> on <site>", "play <video title> video by <channel>",
  "directions from <place> to <place>", "<sum> on the calculator", "type <text> in <app>", "open <name> file",
  "click <thing on screen>", "move <app> to the <corner>".
- A sum to do on the calculator is ONE command ("35 times 44 on the calculator"), even if they also said "open calculator".
- Do not add anything they did not ask for: "click the first video of X" is ONE command, never a search plus a click.
- "side by side" is not a move command.
Reply with JSON only: {"commands": ["...", "..."]}"""


def _nice(name: str) -> str:
    return _NICE.get(name.strip().lower(), name.strip().title())


def _join(names: list[str]) -> str:
    if not names:
        return ""
    return names[0] if len(names) == 1 else ", ".join(names[:-1]) + " and " + names[-1]


def strip_wake(text: str) -> str:
    return WAKE.sub("", text or "", count=1).strip()


def _norm_clause(text: str) -> str:
    t = (text or "").lower().strip()
    t = re.sub(r"[.!?,]+", " ", t)
    t = re.sub(r"\s+", " ", t).strip()
    t = strip_wake(t)
    t = re.sub(r"^(?:please |can you |could you |just |now |ok |okay |and |then )*", "", t)
    t = re.sub(r" (?:please|now|for me)$", "", t)
    return t.strip()


def is_move(text: str) -> bool:
    return bool(_MOVE.match(strip_wake(text).strip(" .!?,;")))


def screen_request(text: str) -> str | None:
    t = _norm_clause(text)
    m = _SCREEN_VERB.match(t)
    if not m or not m.group(1).strip():
        return None
    if re.search(r"\b(?:and|then)\b|,|\btabs?\b.*\b(?:first|second)\b|\b(?:top|bottom) (?:left|right)\b|\bsearch\b", t):
        return None
    if t.startswith(("click", "tap")) or _ON_SCREEN_WORDS.search(m.group(1)):
        return text.strip()
    return None


def looks_compound(text: str) -> bool:
    return len(_COMPOUND_VERBS.findall(text or "")) >= 2 and bool(_JOINERS.search(text or "")) and len((text or "").split()) >= 6


def _asked_for(cmd: str, said: str) -> bool:
    """Drop unrequested hallucinated steps from the compound splitter."""
    c, s = cmd.lower(), said.lower()
    if re.match(r"^\s*(?:search|look up|find)\b", c) and not re.search(r"\b(?:search|look up|find)\b", s):
        return False
    if re.match(r"^\s*move\b", c) and not re.search(r"\b(?:left|right|top|bottom|corner|half|move|put)\b", s):
        return False
    m = re.match(r"^\s*open\s+(?:the\s+)?([a-z][\w .'-]*?)\s*(?:app)?$", c)
    if m:
        main = m.group(1).replace("'s", "").split()
        if (
            main
            and not any(w in s for w in main if len(w) > 2 and w not in ("youtube", "channel", "google"))
            and not all(w in s for w in main)
        ):
            return False
    return True


def _tab_clause(seg: str) -> str:
    c = re.sub(r"^(?:you\s+|just\s+|please\s+|and\s+|then\s+)+", "", seg.strip(" .,;"), flags=re.I)
    c = re.sub(r"\b(?:help me|can you|for me|please)\b\s*", "", c, flags=re.I).strip(" .,;")
    m = re.match(
        rf"^(?:open|go to)\s+(?:the\s+)?{_SITE_WORDS}\s+(?:and\s+)?(?:search|look up|find|show me)\s+(?:for\s+)?(.+)$",
        c,
        re.I,
    )
    if m:
        site_m = re.match(rf"^(?:open|go to)\s+(?:the\s+)?({_SITE_WORDS})", c, re.I)
        site = site_m.group(1).lower() if site_m else "google"
        d = re.match(r"^(?:the\s+)?(?:distance|route|directions?|way)\s+(?:from|between)\s+(.+?)\s+(?:to|and)\s+(.+)$", m.group(1), re.I)
        if d and "maps" in site:
            return f"directions from {d.group(1)} to {d.group(2)}"
        return f"search {m.group(1)} on {site}"
    m = re.match(
        r"^(?:open|play|show me|find)\s+(?:a|an|any|some|the)?\s*(?:youtube\s+)?videos?\s+(?:of|from|by|about|on)\s+(.+?)(?:\s+on\s+youtube)?$",
        c,
        re.I,
    )
    if m:
        return f"search {m.group(1)} on youtube"
    m = re.match(r"^open\s+(?:the\s+|a\s+)?(.+)$", c, re.I)
    if m and (len(m.group(1).split()) > 2 or classify(c)["kind"] == "unknown"):
        return f"search {m.group(1)}"
    if not re.match(r"^(?:open|search|find|look up|show|play|go to|directions?)\b", c, re.I):
        m = re.match(rf"^(.+?)\s+on\s+(?:the\s+)?({_SITE_WORDS})$", c, re.I)
        if m:
            return f"search {m.group(1)} on {m.group(2).lower()}"
        if classify(f"open {c}")["kind"] != "unknown":
            return f"open {c}"
        return f"search {c}"
    return c


def _window_name(clause: str) -> str:
    for pat in (
        r"^search\s+(.+?)\s+on\s+\S.*$",
        r"^search\s+(.+)$",
        r"^directions\s+from\s+(.+?)\s+to\s+",
        r"^open\s+(?:the\s+)?(.+)$",
    ):
        m = re.match(pat, clause, re.I)
        if m:
            return m.group(1).strip()
    return clause


def _split_tabs(t: str) -> list[str] | None:
    if len(_TAB.findall(t)) < 2:
        return None
    parts = _TAB.split(t)[1:]
    out: list[str] = []
    moves: list[str] = []
    for p in parts:
        if not p.strip(" .,;"):
            continue
        corner = _CORNER_END.search(p)
        if corner:
            p = p[: corner.start()]
        clause = _tab_clause(p)
        out.append(clause)
        if corner:
            moves.append(f"move {_window_name(clause)} to the {corner.group(1)}")
    return out + moves


def split(text: str) -> list[str]:
    """Split a chained spoken/typed sentence into independent clauses."""
    t = re.sub(r"[,\s]*\b(?:please|for me|right now)\b[.!]?", "", strip_wake(text), flags=re.I).strip(" .!?,;")
    t = re.sub(
        r"\band\s+(?!(?:open|launch|start|play|search|move|put|then|also)\b)((?:[\w'.-]+\s+){0,3}?[\w'.-]+)\s+(?:on|at|in)\s+(?:the\s+)?"
        r"((?:top|bottom|upper|lower)[\s-]*(?:left|right)|(?:left|right)[\s-]*(?:top|bottom|upper|lower))\b",
        r"and open \1 on the \2",
        t,
        flags=re.I,
    )
    tabs = _split_tabs(t)
    if tabs:
        return tabs
    parts = [p.strip(" .!?,;") for p in _SPLIT.split(t) if p and p.strip(" .!?,;")]
    out: list[str] = []
    placed: list[str] = []
    for p in parts:
        m = _OPEN_AT.match(p)
        if m:
            out.append(f"{m.group(1)} {m.group(2)}")
            placed.append(f"move {m.group(2)} to the {m.group(3)}")
            continue
        m = _OPEN.match(p)
        items = [i.strip() for i in re.split(r",|\band\b|&", m.group(1)) if i.strip()] if m else []
        if (
            m
            and len(items) > 1
            and not re.search(r"\b(?:side by side|corner|browsers?|windows|quarters|grid|top|bottom|left|right)\b", p, re.I)
        ):
            verb = p[: m.start(1)].strip()
            sub = [f"{verb} {i}" for i in items]
            if all(classify(x)["kind"] != "unknown" for x in sub):
                out.extend(sub)
                continue
        out.append(p)
    return out + placed


def classify(clause: str, *, allow_app_load: bool = True) -> dict[str, Any]:
    """Classify one clause into `web | app | browser | new_tab | calc | move | unknown`."""
    c = (clause or "").strip()
    c = re.sub(r"\s+(?:on|in)\s+(?:my\s+|the\s+)?(?:pc|laptop|computer|desktop)\b", "", c, flags=re.I).strip(" ,.")

    # New tab ("open a new tab", "new tab", "another tab")
    if _NEW_TAB.match(c):
        return {"kind": "new_tab", "label": "new tab"}

    # Maps directions / routes (with ASR slip normalization: road/rout/root -> route)
    cm = re.sub(r"\s*\b(?:(?:on|in|using|with|the)\s+)*(?:google\s+maps?|maps)\b", " ", c, flags=re.I).strip(" ,.")
    cm = re.sub(r"\s+", " ", cm)
    cm = re.sub(r"\b(?:road|rout|root|roots|routes)\b", "route", cm, flags=re.I)
    cm = re.sub(r"[\s,.]+(?:right now|now|please|for me|quickly)$", "", cm, flags=re.I)
    rs = re.search(
        r"\b(?:directions|route|navigate|way|path|distance)\s+(?:from\s+)?([a-z][\w .'-]{1,40}?)\s+to\s+([a-z][\w .'-]{1,40}?)$",
        cm,
        re.I,
    )
    if rs and not re.search(r"\b(?:and|also|then)\b", cm[: rs.start()], re.I):
        cm = cm[rs.start() :]
    d = re.match(
        r"^(?:(?:show|give|get)(?: me)?\s+|open\s+)?(?:the\s+)?(?:directions|route|way|path|distance)\s+(?:from\s+)?(.+?)\s+to\s+(.+)$",
        cm,
        re.I,
    ) or re.match(r"^(?:show me\s+)?([a-z][\w .'-]{1,40}?)\s+to\s+([a-z][\w .'-]{1,40}?)\s+(?:distance|directions)$", cm, re.I)
    if d:
        a, b = d.group(1).strip(), d.group(2).strip()
        return {
            "kind": "web",
            "urls": [f"https://www.google.com/maps/dir/{quote_plus(a)}/{quote_plus(b)}"],
            "label": f"Maps: {a} to {b}",
        }

    # Window move / swap
    mv = _MOVE.match(c)
    if mv:
        region = windows_layout.region_of(mv.group(2))
        if region:
            name = re.sub(r"\s+(?:window|tab|browser)$", "", mv.group(1).strip(), flags=re.I)
            return {"kind": "move", "name": name, "region": region, "label": f"{_nice(name)} to the {region}"}

    # Calculator math inside a clause (including "search 30 plus 44" or bare "multiply 23 by 7")
    expr = _extract_calc_expr(c)
    if not expr:
        math_m = _MATH_VERB.match(c)
        if math_m:
            expr = app_launch.math_expr(math_m.group(1)) or app_launch.calc_expr(math_m.group(1))
        elif re.match(r"^(?:please\s+)?(?:multiply|subtract|divide|add|sum|calculate|compute|work out)\b", c, re.I):
            expr = app_launch.calc_expr(c)
    if expr and (
        "calc" in c.lower()
        or re.match(r"^(?:please\s+)?(?:calculate|compute|work out|search|type|do|enter|add|sum|multiply|subtract|divide)\b", c, re.I)
    ):
        return {"kind": "calc", "expr": expr, "label": "Calculator"}

    # Play on YouTube / Spotify
    m = _PLAY.match(c)
    if m and not _ON_SCREEN_WORDS.search(m.group(1)):
        what, site = m.group(1).strip(), (m.group(2) or "youtube").lower()
        return {"kind": "web", "urls": [SEARCH_URL[site].format(q=quote_plus(what))], "label": f"{what} on {_nice(site)}"}

    # Search on known sites (or active browser tab when no specific site is named)
    m = _SEARCH.match(c)
    if m and not (app_launch.math_expr(m.group(1)) and not m.group(2)):
        what, site = m.group(1).strip(), (m.group(2) or "google").lower()
        return {
            "kind": "web",
            "urls": [SEARCH_URL[site].format(q=quote_plus(what))],
            "label": f"{what} on {_nice(site)}",
            "prefer_active": site == "google",
            "is_search": True,
        }

    # Open site / browser / folder / app
    m = _OPEN.match(c)
    if not m:
        return {"kind": "unknown", "label": clause}
    chunk = re.sub(r"^(?:the|my|a|an)\s+", "", m.group(1).strip(), flags=re.I)
    chunk = re.sub(r"\s+(?:app|application|program|browser)$", "", chunk, flags=re.I)
    if chunk.lower() in _BROWSER_OPEN:
        return {"kind": "browser", "name": chunk.lower(), "clause": clause, "label": _nice(chunk)}
    sites = tile_intent.parse_sites(chunk)
    names = [p.strip().lower() for p in re.split(r",|\band\b|&|\+", chunk) if p.strip()]
    if sites and not (
        len(names) == 1
        and names[0] in PREFER_APP
        and app_launch.find(names[0], allow_load=allow_app_load)
    ):
        return {"kind": "web", "urls": sites, "label": ", ".join(_nice(n) for n in names)}
    low_chunk = app_launch._norm(chunk).removesuffix(" folder").strip()
    if low_chunk in app_launch.FOLDERS or app_launch.find(chunk, allow_load=allow_app_load):
        return {"kind": "app", "name": chunk, "clause": clause, "label": _nice(chunk)}
    if low_chunk in app_launch.ALIASES or low_chunk in app_launch.ALIASES.values():
        return {"kind": "app", "name": chunk, "clause": clause, "label": _nice(chunk)}
    return {"kind": "unknown", "label": clause}


def _extract_calc_expr(text: str) -> str | None:
    m = _CALC_OPEN.match(text)
    said = app_launch.calc_expr(text)
    if said:
        app_launch.remember_sum(said)
    recent = app_launch.calc_recent()
    names_calc = bool(re.search(r"\b(?:calculator|calc)\b", text, re.I))
    math_m = _MATH_VERB.match(m.group(1)) if m else (_MATH_VERB.match(text) if (recent or names_calc) else None)
    expr = app_launch.math_expr(math_m.group(1)) if math_m else (app_launch.math_expr(m.group(1)) if m else None)
    if not expr and (recent or names_calc):
        expr = said
    if (
        not expr
        and names_calc
        and app_launch.last_sum()
        and not _CALC_OPEN.match(text)
        and not re.match(r"^\s*(?:open|launch|start)\s+(?:the\s+|my\s+)?calc", text, re.I)
    ):
        expr = app_launch.last_sum()
    return expr


def _spawn_window_glide(hwnd: int = 0, *, before_hwnd: int | None = None) -> None:
    """Kick off a cosmetic cursor glide without blocking fast-path voice replies."""
    if sys.platform != "win32" or not windows_layout.visible_cursor_enabled():
        return
    import threading

    def _run() -> None:
        try:
            if before_hwnd is not None:
                windows_layout.glide_to_new_window(before_hwnd, 0.8)
            else:
                windows_layout.glide_to_window(int(hwnd or 0))
        except Exception:
            pass

    threading.Thread(target=_run, name="thezero-glide", daemon=True).start()


async def _open_web(
    urls: list[str],
    *,
    reuse: bool = True,
    prefer_active: bool = False,
    target_hwnd: int = 0,
) -> tuple[bool, str, list[int]]:
    if not urls:
        return True, "", []
    if len(urls) == 1:
        hwnd = target_hwnd if (target_hwnd and windows_layout._is_valid_window(target_hwnd)) else 0
        if not hwnd and reuse:
            hwnd = await asyncio.to_thread(
                windows_layout.preferred_browser_window,
                urls[0],
                prefer_active=prefer_active,
            )
        if hwnd:
            ok = await asyncio.to_thread(windows_layout.navigate, hwnd, urls[0])
            if ok:
                _spawn_window_glide(hwnd)
                return True, "", [hwnd]
    out = await asyncio.to_thread(windows_layout.open_tiled, len(urls), urls, "", 12.0, reuse)
    if out.get("status") == "failed":
        return False, str(out.get("error") or "Could not open websites."), []
    hwnds = list(out.get("hwnds") or [])
    if hwnds:
        _spawn_window_glide(int(hwnds[-1]))
    return True, "", hwnds


async def _handle_media(text: str) -> str | None:
    t = _norm_clause(text)
    if not t or len(t) > 40:
        return None
    for pat, label, action in _MEDIA_RULES:
        if re.fullmatch(pat, t):
            hwnd, title = windows_layout.target_window()
            if not hwnd:
                return None
            kind, arg = action

            def _run() -> bool:
                windows_layout.focus_window(hwnd)
                time.sleep(0.06)
                if kind == "keys":
                    windows_layout.send_key(*arg)
                    return True
                if kind == "video":
                    if "youtube" in title.lower():
                        windows_layout.send_key(arg)
                        return True
                    if arg == "k":
                        windows_layout.send_key("space")
                        return True
                return False

            ok = await asyncio.to_thread(_run)
            return f"{label}." if ok else None
    return None


async def _handle_calc(text: str) -> str | None:
    names_calc = bool(re.search(r"\b(?:calculator|calc)\b", text, re.I))
    # Only grab standalone math when Calculator is explicitly named or recently opened
    if not names_calc and not app_launch.calc_recent():
        return None
    expr = _extract_calc_expr(text)
    if not expr:
        return None
    ok = await asyncio.to_thread(app_launch.calculator_type, expr)
    value = app_launch.eval_expr(expr)
    if not ok:
        return "I opened Calculator, but Windows did not let me type into it."
    if sys.platform == "win32" and windows_layout.visible_cursor_enabled():
        hwnd = await asyncio.to_thread(windows_layout.find_window_exact, "Calculator")
        if hwnd:
            await asyncio.to_thread(windows_layout.glide_to_window, hwnd)
    return f"{value}. It's on the calculator." if value else "Typed it into the calculator."


async def _handle_open_channel(text: str, recent_names: RecentNames | None) -> str | None:
    norm = _norm_clause(text)
    if re.search(r"\b(?:and|also|then)\b|,", re.sub(r"^open youtube and\s+", "", norm)):
        return None
    m = _CHANNEL.match(norm)
    if not m:
        return None
    name = (m.group("a") or m.group("b") or "").strip()
    if not name or name in ("my", "the", "this", "that", "his", "her", "their"):
        return None
    import httpx

    async with httpx.AsyncClient(timeout=8.0, follow_redirects=True, headers=youtube.HEADERS) as client:
        cid = await youtube.channel_id(client, name)
    if not cid:
        return None
    if recent_names is not None:
        recent_names.remember(name)
    ok, err, _ = await _open_web([f"https://www.youtube.com/channel/{cid}/videos"])
    return f"Opened {name.title()}'s YouTube channel." if ok else (err or None)


async def _handle_latest_video(text: str, recent_names: RecentNames | None) -> str | None:
    t = re.sub(r"^(?:(?:so|yeah|now|okay|ok|and|then|please|great|nice|also|just)[\s,.!]+)+", "", _norm_clause(text))
    if re.search(r"\b(?:and|also|then)\b|,", t):
        return None
    m = _LATEST.match(t)
    if not m:
        return None
    name = (m.group("a") or m.group("b") or "").strip()
    if not name:
        return None
    res = await youtube.latest(name, count=1)
    if res.get("videos"):
        vid = res["videos"][0]
        if recent_names is not None:
            recent_names.remember(res.get("channel") or name)
        ok, err, _ = await _open_web([vid["url"]])
        return f"Playing {vid['title'][:70]}." if ok else (err or None)
    return None


async def _handle_play_named(words: str) -> str | None:
    m = _NAMED_VIDEO.match(_norm_clause(words))
    if not m or re.search(r"\b(?:this|that|it|first|second|third|last|next)\b", m.group(1)):
        return None
    q = " ".join(x for x in (m.group(1), m.group(2)) if x)
    found = await youtube.search(q, count=1)
    if not found:
        return None
    ok, err, _ = await _open_web([found[0]["url"]])
    return f"Playing {found[0]['title'][:70]}." if ok else (err or None)


async def _handle_type_into(text: str) -> str | None:
    m = _TYPE_INTO.match(_norm_clause(text))
    if not m:
        return None
    app = m.group(2).strip()
    if app in ("calculator", "calc"):
        return None
    keep = re.search(r"'([^']+)'|\"([^\"]+)\"", text)
    if keep:
        body = keep.group(1) or keep.group(2)
    else:
        raw_m = re.search(r"(?:type|write|enter)\s+(.+?)\s+(?:in|into|on|inside)\s+", text, re.I)
        body = raw_m.group(1) if raw_m else m.group(1)
    ok, msg = await asyncio.to_thread(app_launch.type_into_app, app, body, full_utterance=text)
    return msg if ok else None


_UNDO = re.compile(
    r"^(?:please\s+)?(?:undo(?:\s+(?:that|it|last\s+action|my\s+last\s+action))?|revert(?:\s+that)?|restore\s+(?:that\s+)?(?:window|tab))[.!]*$",
    re.I,
)


_WIN_MIN_ALL = re.compile(
    r"^(?:please\s+)?(?:minimi[sz]e|minize|hide|clear)\s+(?:all(?:\s+(?:the\s+|my\s+)?windows)?|everything|desktop)$|^show\s+(?:the\s+|my\s+)?desktop$",
    re.I,
)
_WIN_RESTORE_ALL = re.compile(
    r"^(?:please\s+)?(?:restore|unminimi[sz]e|show|bring\s+back)\s+(?:all(?:\s+(?:the\s+|my\s+)?windows)?|everything)$",
    re.I,
)
_WIN_OP = re.compile(
    r"^(?:please\s+)?(?P<op>minimi[sz]e|minize|maximi[sz]e|maxize|restore|unminimi[sz]e|close|quit|exit|switch\s+to|focus|bring\s+to\s+front)\s+(?:the\s+|my\s+)?(?P<target>.+?)(?:\s+(?:window|app|application))?[.!?]*$",
    re.I,
)
_WIN_CURRENT = re.compile(
    r"^(?:please\s+)?(?P<op>minimi[sz]e|minize|maximi[sz]e|maxize|restore|unminimi[sz]e|close)(?:\s+(?:this|the|current|active)(?:\s+window)?)?[.!?]*$",
    re.I,
)
_SYS_ACTIONS: tuple[tuple[str, str, str], ...] = (
    (r"(?:mute|unmute)(?:\s+(?:the\s+|my\s+)?(?:sound|audio|volume|pc|computer|speakers?))?", "Toggled mute", "mute"),
    (r"(?:turn\s+up(?:\s+the)?\s+volume|volume\s+up|increase(?:\s+the)?\s+volume|raise(?:\s+the)?\s+volume|louder)", "Volume up", "vol_up"),
    (r"(?:turn\s+down(?:\s+the)?\s+volume|volume\s+down|decrease(?:\s+the)?\s+volume|lower(?:\s+the)?\s+volume|quieter)", "Volume down", "vol_down"),
    (r"(?:take\s+(?:a\s+)?)?(?:screenshot|screen\s*shot|screnshot|snip|capture\s+screen)", "Opened Snipping Tool", "screenshot"),
    (r"lock\s+(?:the\s+|my\s+)?(?:screen|pc|computer|laptop|windows)", "Locked screen", "lock"),
    (r"(?:open\s+)?task\s*manager", "Opened Task Manager", "taskmgr"),
    (r"(?:open\s+)?(?:windows\s+)?settings", "Opened Windows Settings", "settings"),
    (r"(?:open\s+)?emoji(?:\s+picker)?", "Opened emoji picker", "emoji"),
    (r"(?:open\s+)?clipboard\s+history", "Opened clipboard history", "clipboard_history"),
    (r"(?:new|create)\s+(?:virtual\s+)?desktop", "Created new desktop", "desktop_new"),
    (r"(?:next|switch)\s+(?:virtual\s+)?desktop", "Next desktop", "desktop_next"),
    (r"(?:previous|prev)\s+(?:virtual\s+)?desktop", "Previous desktop", "desktop_prev"),
    (r"(?:next\s+window|switch\s+window|alt\s*tab)", "Switched window", "alt_tab"),
    (r"(?:scroll\s+down|go\s+down)(?:\s+a\s+(?:bit|lot|little))?", "Scrolled down", "scroll_down"),
    (r"(?:scroll\s+up|go\s+up)(?:\s+a\s+(?:bit|lot|little))?", "Scrolled up", "scroll_up"),
    (r"(?:scroll\s+to\s+(?:the\s+)?top|go\s+to\s+(?:the\s+)?top|top\s+of\s+(?:the\s+)?page)", "Scrolled to top", "home"),
    (r"(?:scroll\s+to\s+(?:the\s+)?bottom|go\s+to\s+(?:the\s+)?bottom|bottom\s+of\s+(?:the\s+)?page)", "Scrolled to bottom", "end"),
    (r"page\s+down", "Page down", "pgdn"),
    (r"page\s+up", "Page up", "pgup"),
    (r"(?:reload|refresh)(?:\s+(?:the|this)\s+page)?", "Reloaded page", "reload"),
    (r"(?:actually\s*,?\s*)?go\s+back|navigate\s+back|previous\s+page", "Went back", "back"),
    (r"go\s+forward|navigate\s+forward|next\s+page", "Went forward", "forward"),
    (r"zoom\s+in(?:\s+on\s+(?:the\s+|this\s+)?page)?", "Zoomed in", "zoom_in"),
    (r"zoom\s+out(?:\s+on\s+(?:the\s+|this\s+)?page)?", "Zoomed out", "zoom_out"),
    (r"reset\s+zoom|normal\s+zoom", "Reset zoom", "zoom_reset"),
    (r"select\s+all", "Selected all", "select_all"),
    (r"copy(?:\s+(?:that|this|it|selection))?", "Copied", "copy"),
    (r"paste(?:\s+(?:that|this|it|here))?", "Pasted", "paste"),
    (r"cut(?:\s+(?:that|this|it|selection))?", "Cut", "cut"),
    (r"save(?:\s+(?:this|the\s+file|it))?", "Saved", "save"),
    (r"find\s+on\s+page|open\s+find", "Opened Find", "find"),
    (r"close\s+(?:this|that|the|current)?\s*tab", "Closed tab", "close_tab"),
    (r"reopen\s+(?:closed\s+|last\s+)?tab", "Reopened tab", "reopen_tab"),
)
_TIME_RE = re.compile(r"^(?:what(?:'s|\s+is)\s+the\s+time|tell\s+me\s+the\s+time|current\s+time|time\s+now)[?.!]*$", re.I)
_DATE_RE = re.compile(r"^(?:what(?:'s|\s+is)\s+(?:the|today'?s)\s+date|today'?s\s+date|what\s+day\s+is\s+(?:it|today))[?.!]*$", re.I)


async def _handle_window_control(text: str, history: Any | None = None) -> str | None:
    clean = strip_wake(text).strip()
    if not clean:
        return None
    # Do not hijack "close <X> tab" (handled by browser tab awareness).
    if re.search(r"\btab\b", clean, re.I):
        return None

    if _WIN_MIN_ALL.match(clean):
        n = await asyncio.to_thread(windows_layout.minimize_all_windows)
        return f"Minimized {n} window(s)." if n else "Showing desktop."

    if _WIN_RESTORE_ALL.match(clean):
        n = await asyncio.to_thread(windows_layout.restore_all_windows)
        return f"Restored {n} window(s)." if n else "No minimized windows to restore."

    mc = _WIN_CURRENT.match(clean)
    if mc:
        op = mc.group("op").lower()
        hwnd, title = await asyncio.to_thread(windows_layout.target_window)
        if not hwnd:
            return "No active window found."
        if op.startswith(("min",)):
            prev_rect = await asyncio.to_thread(windows_layout.get_window_rect, hwnd)
            ok = await asyncio.to_thread(windows_layout.minimize_window, hwnd)
            if ok and history is not None and prev_rect is not None and hasattr(history, "push_undo"):
                history.push_undo("move_window", label=title[:30], hwnd=hwnd, rect=prev_rect)
            return f"Minimized {title[:40]}." if ok else "Couldn't minimize that window."
        if op.startswith(("max",)):
            ok = await asyncio.to_thread(windows_layout.maximize_window, hwnd)
            return f"Maximized {title[:40]}." if ok else "Couldn't maximize that window."
        if op.startswith(("rest", "unmin")):
            ok = await asyncio.to_thread(windows_layout.restore_window, hwnd)
            return f"Restored {title[:40]}." if ok else "Couldn't restore that window."
        if op == "close":
            ok = await asyncio.to_thread(windows_layout.close_window, hwnd)
            return f"Closed {title[:40]}." if ok else "Couldn't close that window."

    m = _WIN_OP.match(clean)
    if m:
        op = m.group("op").lower()
        target = m.group("target").strip()
        if not target or target.lower() in {"tab", "all", "everything", "windows", "all windows"}:
            return None
        hwnd, title = await asyncio.to_thread(windows_layout.find_any_window, target)
        if not hwnd:
            return None
        label = (title or target)[:40]
        if op.startswith(("min",)):
            prev_rect = await asyncio.to_thread(windows_layout.get_window_rect, hwnd)
            ok = await asyncio.to_thread(windows_layout.minimize_window, hwnd)
            if ok and history is not None and prev_rect is not None and hasattr(history, "push_undo"):
                history.push_undo("move_window", label=label, hwnd=hwnd, rect=prev_rect)
            return f"Minimized {label}." if ok else f"Couldn't minimize {target}."
        if op.startswith(("max",)):
            ok = await asyncio.to_thread(windows_layout.maximize_window, hwnd)
            return f"Maximized {label}." if ok else f"Couldn't maximize {target}."
        if op.startswith(("rest", "unmin")):
            ok = await asyncio.to_thread(windows_layout.restore_window, hwnd)
            return f"Restored {label}." if ok else f"Couldn't restore {target}."
        if op in {"close", "quit", "exit"}:
            ok = await asyncio.to_thread(windows_layout.close_window, hwnd)
            return f"Closed {label}." if ok else f"Couldn't close {target}."
        if op.startswith(("switch", "focus", "bring")):
            ok = await asyncio.to_thread(windows_layout.restore_window, hwnd)
            if ok:
                _spawn_window_glide(hwnd)
                return f"Switched to {label}."
            return f"Couldn't switch to {target}."
    return None


async def _handle_system_actions(text: str, history: Any | None = None) -> str | None:
    import datetime as dt
    import os

    clean = strip_wake(text).strip()
    if _TIME_RE.match(clean):
        return f"It's {dt.datetime.now().strftime('%I:%M %p').lstrip('0')}."
    if _DATE_RE.match(clean):
        return f"Today is {dt.datetime.now().strftime('%A, %B %d, %Y')}."

    norm = _norm_clause(text)
    if not norm or len(norm) > 50:
        return None
    for pat, label, code in _SYS_ACTIONS:
        if not re.fullmatch(pat, norm):
            continue
        if code == "mute":
            await asyncio.to_thread(windows_layout.send_key, "volume_mute")
        elif code == "vol_up":
            for _ in range(4):
                await asyncio.to_thread(windows_layout.send_key, "volume_up")
        elif code == "vol_down":
            for _ in range(4):
                await asyncio.to_thread(windows_layout.send_key, "volume_down")
        elif code == "screenshot":
            await asyncio.to_thread(windows_layout.send_key, "win", "shift", "s")
        elif code == "lock":
            await asyncio.to_thread(windows_layout.lock_screen)
        elif code == "taskmgr":
            await asyncio.to_thread(windows_layout.send_key, "ctrl", "shift", "esc")
        elif code == "settings":
            await asyncio.to_thread(os.startfile, "ms-settings:")
        elif code == "emoji":
            await asyncio.to_thread(windows_layout.send_key, "win", "period")
        elif code == "clipboard_history":
            await asyncio.to_thread(windows_layout.send_key, "win", "v")
        elif code == "desktop_new":
            await asyncio.to_thread(windows_layout.send_key, "win", "ctrl", "d")
        elif code == "desktop_next":
            await asyncio.to_thread(windows_layout.send_key, "win", "ctrl", "right")
        elif code == "desktop_prev":
            await asyncio.to_thread(windows_layout.send_key, "win", "ctrl", "left")
        elif code == "alt_tab":
            await asyncio.to_thread(windows_layout.send_key, "alt", "tab")
        elif code == "scroll_down":
            amt = -10 if "lot" in norm else -3 if ("bit" in norm or "little" in norm) else -6
            await asyncio.to_thread(windows_layout.scroll_wheel, amt)
        elif code == "scroll_up":
            amt = 10 if "lot" in norm else 3 if ("bit" in norm or "little" in norm) else 6
            await asyncio.to_thread(windows_layout.scroll_wheel, amt)
        elif code == "home":
            await asyncio.to_thread(windows_layout.send_key, "home")
        elif code == "end":
            await asyncio.to_thread(windows_layout.send_key, "end")
        elif code == "pgdn":
            await asyncio.to_thread(windows_layout.send_key, "pgdn")
        elif code == "pgup":
            await asyncio.to_thread(windows_layout.send_key, "pgup")
        elif code == "reload":
            await asyncio.to_thread(windows_layout.send_key, "ctrl", "r")
        elif code == "back":
            await asyncio.to_thread(windows_layout.send_key, "alt", "left")
        elif code == "forward":
            await asyncio.to_thread(windows_layout.send_key, "alt", "right")
        elif code == "zoom_in":
            await asyncio.to_thread(windows_layout.send_key, "ctrl", "plus")
        elif code == "zoom_out":
            await asyncio.to_thread(windows_layout.send_key, "ctrl", "minus")
        elif code == "zoom_reset":
            await asyncio.to_thread(windows_layout.send_key, "ctrl", "zero")
        elif code == "select_all":
            await asyncio.to_thread(windows_layout.send_key, "ctrl", "a")
        elif code == "copy":
            await asyncio.to_thread(windows_layout.send_key, "ctrl", "c")
        elif code == "paste":
            await asyncio.to_thread(windows_layout.send_key, "ctrl", "v")
        elif code == "cut":
            await asyncio.to_thread(windows_layout.send_key, "ctrl", "x")
        elif code == "save":
            await asyncio.to_thread(windows_layout.send_key, "ctrl", "s")
        elif code == "find":
            await asyncio.to_thread(windows_layout.send_key, "ctrl", "f")
        elif code == "close_tab":
            if history is not None and hasattr(history, "push_undo"):
                history.push_undo("close_tab", label="tab", hwnd=windows_layout.LAST_BROWSER_HWND)
            await asyncio.to_thread(windows_layout.send_key, "ctrl", "w")
        elif code == "reopen_tab":
            await asyncio.to_thread(windows_layout.send_key, "ctrl", "shift", "t")
        return f"{label}."
    return None


async def _handle_undo(text: str, history: Any | None) -> str | None:
    if history is None or not hasattr(history, "pop_undo"):
        return None
    if not _UNDO.match(strip_wake(text).strip()):
        return None
    entry = history.pop_undo()
    if entry is None:
        return "Nothing to undo right now."
    if entry.kind == "move_window" and entry.hwnd and entry.rect is not None:
        ok = await asyncio.to_thread(windows_layout.restore_window_rect, entry.hwnd, entry.rect)
        if ok:
            if sys.platform == "win32" and windows_layout.visible_cursor_enabled():
                await asyncio.to_thread(windows_layout.glide_to_window, entry.hwnd)
            return f"Restored {entry.label or 'window'} to its previous position."
        return "Couldn't restore that window's previous position."
    if entry.kind == "close_tab":
        hwnd = entry.hwnd if (entry.hwnd and windows_layout._is_valid_window(entry.hwnd)) else windows_layout.LAST_BROWSER_HWND
        if hwnd and windows_layout._is_valid_window(hwnd):
            await asyncio.to_thread(windows_layout.focus_window, hwnd)
            await asyncio.sleep(0.06)
        await asyncio.to_thread(windows_layout.send_key, "ctrl", "shift", "t")
        if hwnd and sys.platform == "win32" and windows_layout.visible_cursor_enabled():
            await asyncio.to_thread(windows_layout.glide_to_window, hwnd)
        return f"Reopened closed tab{f': {entry.label}' if entry.label else ''}."
    if entry.kind == "clipboard_set":
        ok = await asyncio.to_thread(windows_layout.set_clipboard, entry.previous_text)
        return "Restored the previous clipboard text." if ok else "Couldn't restore clipboard."
    return "Couldn't undo that action."


async def _handle_open_file(text: str) -> str | None:
    m = _OPEN_FILE.match(_norm_clause(text))
    if not m:
        return None
    out = await asyncio.to_thread(app_launch.open_local_file, m.group(1))
    if out.get("status") == "opened":
        if sys.platform == "win32" and windows_layout.visible_cursor_enabled():
            await asyncio.to_thread(windows_layout.glide_to_new_window, 0, 0.8)
        return f"Opened {out.get('name', 'file')}."
    return None


async def _handle_screen_pick(text: str, provider: Any | None, *, live: bool = True) -> str | None:
    words = screen_request(text)
    if not words:
        return None
    is_web = bool(
        re.search(
            r"\b(?:video|channel|link|result|short|post|thumbnail|playlist|comment|profile|subscribe|tab|repo|repository|article)\b",
            _norm_clause(text),
        )
    )
    hwnd, _title = windows_layout.browser_window_for(text) if is_web else windows_layout.target_window()
    if is_web and not hwnd:
        return await _handle_play_named(words)
    if not hwnd:
        hwnd, _title = windows_layout.target_window()
    if not hwnd or provider is None:
        return None
    what = await screen_click.act(provider, hwnd, words, live=live)
    if what == screen_click.ALREADY_TEXT:
        return "It's already open."
    if what:
        return f"Opened {what}."
    if re.search(r"\b(?:this|that|it|one|first|second|third|fourth|fifth|last|next|top)\b", _norm_clause(words)):
        return "I can't see that on your screen."
    return await _handle_play_named(words)


async def _handle_chain(text: str, history: Any | None = None) -> str | None:
    clauses = split(text)
    if not clauses:
        return None
    if re.search(r"\b(?:summar\w*|mails?|emails?|remind\w*|schedule\w*|news|weather|explain|tell me)\b", text, re.I) or re.match(
        r"^\s*(?:what|why|how|who|when|where|which|can|could|should|is|are|do|does)\b",
        strip_wake(text),
        re.I,
    ):
        return None
    parsed = [classify(c) for c in clauses]
    if any(p["kind"] == "unknown" for p in parsed):
        return None

    single_web_search = len(parsed) == 1 and parsed[0]["kind"] == "web"
    if len(parsed) == 1 and parsed[0]["kind"] == "app":
        # Let single app launch go through fast app_launch handler
        return None
    if len(parsed) == 1 and parsed[0]["kind"] == "web" and not single_web_search:
        return None

    urls = [u for p in parsed if p["kind"] == "web" for u in p["urls"]][:6]
    browsers = [p for p in parsed if p["kind"] == "browser"]
    new_tabs = [p for p in parsed if p["kind"] == "new_tab"]
    apps = [p for p in parsed if p["kind"] == "app"]
    calcs = [p for p in parsed if p["kind"] == "calc"]
    moves = [p for p in parsed if p["kind"] == "move"]

    said: list[str] = []
    web_hwnds: list[int] = []
    errors: list[str] = []
    active_browser_hwnd = 0

    # Launch/focus any explicitly named browser first so "open chrome and open a new tab"
    # or "open chrome and search bmw" targets that exact browser, never the OS default.
    for b in browsers:
        h = await asyncio.to_thread(windows_layout.open_browser_window, b["name"])
        if h:
            active_browser_hwnd = h
            said.append(f"Opened {b['label']}")
        else:
            errors.append(f"Couldn't open {b['label']}")

    # Open new tab(s) inside the target/active browser and mark recent_new_tab.
    for _ in new_tabs:
        ok = await asyncio.to_thread(windows_layout.open_new_tab, active_browser_hwnd)
        if ok:
            active_browser_hwnd = windows_layout.LAST_BROWSER_HWND or active_browser_hwnd
            said.append("Opened a new tab")
        else:
            errors.append("Couldn't open a new tab")

    prefer_active_web = bool(active_browser_hwnd) or any(p.get("prefer_active") for p in parsed if p["kind"] == "web")

    jobs = []
    if urls:
        jobs.append(
            _open_web(
                urls,
                prefer_active=prefer_active_web,
                target_hwnd=active_browser_hwnd if len(urls) == 1 else 0,
            )
        )
    if apps:

        async def _launch_apps():
            out = []
            for a in apps:
                out.append(await asyncio.to_thread(app_launch.open_app, a["name"]))
            return out

        jobs.append(_launch_apps())

    if jobs:
        async with asyncio.timeout(25.0):
            results = await asyncio.gather(*jobs, return_exceptions=True)
        idx = 0
        if urls:
            res = results[idx]
            idx += 1
            if isinstance(res, BaseException):
                errors.append(f"Couldn't open sites: {res}")
            else:
                ok, err, hwnds = res
                web_hwnds = hwnds
                if ok:
                    said.append("Opened " + _join([p["label"] for p in parsed if p["kind"] == "web"]))
                else:
                    errors.append(err or "Couldn't open sites")
        if apps:
            res = results[idx]
            if isinstance(res, list):
                opened_names = []
                for a, r in zip(apps, res):
                    if isinstance(r, dict) and r.get("status") == "opened":
                        opened_names.append(str(r.get("app") or a["label"]))
                    else:
                        errors.append(f"Couldn't open {a['label']}")
                if opened_names:
                    said.append("Opened " + _join(opened_names))

    # Arrange mixed web + app windows into a clean grid in requested order
    if apps and len(apps) + len(urls) >= 2:
        order: list[int] = []
        pool = list(web_hwnds)
        for p in parsed:
            if p["kind"] == "web":
                for _ in p["urls"]:
                    if pool:
                        order.append(pool.pop(0))
            elif p["kind"] == "app":
                h = await asyncio.to_thread(windows_layout.find_by_title, p["label"], 3.0, tuple(order))
                if h:
                    order.append(h)
        if len(order) >= 2:
            await asyncio.to_thread(windows_layout.tile, order[:6])
            windows_layout.LAST_TILED[:] = order[:6]

    # Run Calculator expressions sequentially after windows settle
    for calc in calcs:
        ok = await asyncio.to_thread(app_launch.calculator_type, calc["expr"])
        val = app_launch.eval_expr(calc["expr"])
        if ok:
            said.append(f"Calculator: {val}" if val else "Typed in Calculator")
        else:
            errors.append("Couldn't type into Calculator")

    # Apply moves/swaps last (saving previous rect for undo)
    last_moved_hwnd = 0
    for mv in moves:
        h = await asyncio.to_thread(windows_layout.find_by_title, mv["name"], 1.5)
        prev_rect = await asyncio.to_thread(windows_layout.get_window_rect, h) if h else None
        if h and await asyncio.to_thread(windows_layout.move_to, h, mv["region"]):
            last_moved_hwnd = h
            if history is not None and prev_rect is not None and hasattr(history, "push_undo"):
                history.push_undo("move_window", label=_nice(mv["name"]), hwnd=h, rect=prev_rect)
            said.append(f"Moved {_nice(mv['name'])} to the {mv['region']}")
        else:
            errors.append(f"Couldn't find a {mv['name']} window")
    if last_moved_hwnd and sys.platform == "win32" and windows_layout.visible_cursor_enabled():
        await asyncio.to_thread(windows_layout.glide_to_window, last_moved_hwnd)

    if errors:
        return "; ".join(errors + said) + "."
    if said:
        return "; ".join(said) + "."
    return None


async def split_compound(text: str, provider: Any) -> list[str]:
    """Use one fast text-only call on `provider` to split a multi-part request."""
    if provider is None:
        return []
    chunks: list[str] = []
    try:
        async with asyncio.timeout(10.0):
            async for delta in provider.stream(
                [Message("system", _COMPOUND_PROMPT), Message("user", text)],
                max_tokens=320,
            ):
                chunks.append(str(delta))
    except Exception as exc:
        log.debug("compound split failed: %s", exc)
        return []
    raw = "".join(chunks).strip()
    m = re.search(r"\{.*\}", raw, re.S)
    try:
        cmds = [str(c).strip() for c in json.loads(m.group(0)).get("commands", []) if str(c).strip()] if m else []
    except (ValueError, AttributeError):
        return []
    return [c for c in cmds if _asked_for(c, text)][:8]


def _is_opener_cmd(cmd: str) -> bool:
    if re.search(r"\b(?:type|write|click|tap|calculate|compute|times|plus|minus|divided|scroll|pause|move)\b", cmd, re.I):
        return False
    if re.search(r"\b(?:latest|newest|recent|first|second|third|last)\s+(?:video|short|one)\b", cmd, re.I):
        return False
    if screen_request(cmd):
        return False
    return bool(re.match(r"^\s*(?:open|launch|start|search|look up|show(?: me)?|go to|take me to|directions)\b", cmd, re.I))


_SWITCH_TAB = re.compile(
    r"^(?:please\s+)?(?:switch|go|jump|change)\s+(?:to\s+)?(?:the\s+|my\s+)?(.+?)\s+tab$",
    re.I,
)
_CLOSE_TAB = re.compile(
    r"^(?:please\s+)?close\s+(?:the\s+|my\s+)?(.+?)\s+tab$",
    re.I,
)
_LIST_TABS = re.compile(
    r"^(?:which|what)\s+(?:tabs?|pages?|url)\s+(?:are|is)\s+(?:open|active|showing)(?:\s+right now)?[?.!]*$"
    r"|^list\s+(?:my\s+|the\s+)?(?:open\s+)?tabs[?.!]*$",
    re.I,
)
_REMIND_LIST = re.compile(
    r"^(?:list|show|what\s+are)\s+(?:my\s+|the\s+)?reminders[?.!]*$|^my\s+reminders[?.!]*$",
    re.I,
)
_REMIND_CANCEL = re.compile(
    r"^(?:please\s+)?(?:cancel|delete|remove)\s+(?:the\s+|my\s+)?reminder\s+(?:for\s+|to\s+|about\s+)?(.+?)[.!]*$",
    re.I,
)
_GLOBAL_MEDIA: list[tuple[str, str, str]] = [
    (r"(?:next|skip)\s+(?:song|track|music)", "Next track", "media_next"),
    (r"(?:previous|prev|last)\s+(?:song|track|music)", "Previous track", "media_prev"),
    (r"(?:pause|resume|play)\s+(?:the\s+)?(?:music|song|track|spotify)", "Play / pause music", "media_play_pause"),
    (r"stop\s+(?:the\s+)?(?:music|song|track|spotify)", "Stopped music", "media_stop"),
]
_REMEMBER = re.compile(
    r"^(?:please\s+)?remember\s+(?:that\s+)?(.+?)[.!]*$",
    re.I,
)
_RECALL = re.compile(
    r"^(?:what\s+do\s+you\s+remember|recall)(?:\s+(?:about|for)\s+(.+?))?[?.!]*$",
    re.I,
)
_FORGET = re.compile(
    r"^(?:please\s+)?forget\s+(?:that\s+|about\s+)?(.+?)[.!]*$",
    re.I,
)


async def _handle_browser_tabs(text: str, history: Any | None = None) -> str | None:
    from .act import browser_tabs

    clean = strip_wake(text).strip()
    if _LIST_TABS.match(clean):
        return await asyncio.to_thread(browser_tabs.describe_tabs)
    mc = _CLOSE_TAB.match(clean)
    if mc:
        query = mc.group(1).strip()
        if query.lower() not in {"this", "that", "the", "current"}:
            out = await asyncio.to_thread(browser_tabs.close_tab, query)
            if out.get("ok"):
                if history is not None and hasattr(history, "push_undo"):
                    history.push_undo(
                        "close_tab",
                        label=str(out.get("title") or query),
                        hwnd=int(out.get("hwnd") or 0),
                    )
                if sys.platform == "win32" and windows_layout.visible_cursor_enabled():
                    await asyncio.to_thread(windows_layout.glide_to_window, int(out.get("hwnd") or 0))
                return f"Closed tab: {out.get('title', query)}."
            return str(out.get("error") or f"Could not find a tab matching {query}.")
    m = _SWITCH_TAB.match(clean)
    if m:
        query = m.group(1).strip()
        if query.lower() in {"next", "previous", "prev", "last"}:
            if query.lower() != "last":
                return None  # next/prev handled by instant shortcut Ctrl+Tab
        out = await asyncio.to_thread(browser_tabs.switch_to_tab, query)
        if out.get("ok"):
            return f"Switched to {out.get('title', 'tab')}."
        return str(out.get("error") or f"Could not find a tab matching {query}.")
    return None


def _handle_reminders(text: str, reminder_store: Any | None) -> str | None:
    if reminder_store is None:
        return None
    from .reminders import format_fire_time, parse_reminder

    clean = strip_wake(text).strip()
    if re.match(r"^(?:please\s+)?remind\s+me\b", clean, re.I):
        parsed = parse_reminder(clean)
        if parsed is None:
            return "Tell me when—for example: 'remind me in 5 minutes to check email'."
        msg, fire_at = parsed
        reminder_store.add(msg, fire_at)
        return f"Reminder set {format_fire_time(fire_at)}: {msg}."
    if _REMIND_LIST.match(clean):
        items = reminder_store.list_pending(limit=8)
        if not items:
            return "No pending reminders."
        return "Reminders: " + "; ".join(f"{r['text']} ({format_fire_time(r['fire_at'])})" for r in items) + "."
    mc = _REMIND_CANCEL.match(clean)
    if mc:
        removed = reminder_store.cancel(mc.group(1).strip())
        return f"Cancelled {removed} reminder(s)." if removed else "No matching reminder found."
    return None


async def _handle_global_media(text: str) -> str | None:
    t = _norm_clause(text)
    for pat, label, vk_name in _GLOBAL_MEDIA:
        if re.fullmatch(pat, t):
            await asyncio.to_thread(windows_layout.send_key, vk_name)
            return f"{label}."
    return None


def _handle_memory(text: str, memory_store: Any | None) -> str | None:
    if memory_store is None:
        return None
    clean = strip_wake(text).strip()
    m = _REMEMBER.match(clean)
    if m:
        fact = m.group(1).strip()
        kv = re.match(r"^my\s+([a-z][\w ]{1,30}?)\s+is\s+(.+)$", fact, re.I)
        key = kv.group(1).strip().lower() if kv else ""
        res = memory_store.remember(fact, fact_key=key, source="user")
        if res.get("status") == "active":
            return f"Remembered: {fact}."
        return None
    m = _RECALL.match(clean)
    if m:
        q = (m.group(1) or "").strip()
        hits = memory_store.search(q, limit=5)
        if not hits:
            return f"I don't have anything saved about {q}." if q else "I don't have any saved memories yet."
        return "I remember: " + "; ".join(h["content"] for h in hits) + "."
    m = _FORGET.match(clean)
    if m:
        target = m.group(1).strip()
        removed = memory_store.forget(target)
        return f"Forgot {removed} item(s)." if removed else f"Nothing saved matched {target}."
    return None


_FOLLOWUP_MOVE = re.compile(
    r"^(?:please\s+)?(?:move|put|place|snap|shift|send)\s+(?:that|it|this|the\s+last\s+(?:one|window))\s+(?:to|on|in|into|at)\s+(?:the\s+)?(.+?)[.!]*$",
    re.I,
)
_FOLLOWUP_SEARCH_ON = re.compile(
    r"^(?:please\s+)?search\s+(?:that|it|this|for\s+that)\s+(?:on|in)\s+(youtube|google|maps|google maps|amazon|flipkart|spotify|github)(?:\s+instead)?[.!]*$",
    re.I,
)
_FOLLOWUP_AGAIN = re.compile(
    r"^(?:please\s+)?(?:open|do|run)\s+(?:that|it)\s+again[.!]*$",
    re.I,
)


async def _handle_followup(text: str, history: Any | None) -> str | None:
    if history is None:
        return None
    clean = strip_wake(text).strip()

    m = _FOLLOWUP_MOVE.match(clean)
    if m:
        region = windows_layout.region_of(m.group(1))
        ev = history.last_window_target()
        if region and ev is not None:
            hwnd = ev.hwnd if (ev.hwnd and windows_layout._is_valid_window(ev.hwnd)) else 0
            if not hwnd and ev.target:
                hwnd = await asyncio.to_thread(windows_layout.find_by_title, ev.target, 1.0)
            if hwnd and await asyncio.to_thread(windows_layout.move_to, hwnd, region):
                history.record("move", target=ev.target, hwnd=hwnd, region=region, command=clean)
                return f"Moved {ev.target or 'window'} to the {region}."
            return f"Could not find {ev.target or 'that window'} to move."

    m = _FOLLOWUP_SEARCH_ON.match(clean)
    if m:
        site = m.group(1).lower()
        q = history.last_search_query()
        if q and site in SEARCH_URL:
            url = SEARCH_URL[site].format(q=quote_plus(q))
            ok, err, hwnds = await _open_web([url], prefer_active=False)
            if ok:
                history.record("search", target=site, query=q, url=url, hwnd=hwnds[0] if hwnds else 0, command=f"search {q} on {site}")
                return f"Searching {q} on {_nice(site)}."
            return err or f"Could not search {q} on {_nice(site)}."

    if _FOLLOWUP_AGAIN.match(clean):
        prev = history.last_open_command()
        if prev and prev.lower() != clean.lower():
            return await try_handle_fast(prev, live=True, provider=None, allow_screen_click=False)

    return None


def _learn_parameterized(text: str, shortcut_store: Any | None) -> None:
    if shortcut_store is None:
        return
    clean = strip_wake(text).strip()
    m = _SEARCH.match(clean)
    if m and m.group(1).strip():
        what = m.group(1).strip()
        site = (m.group(2) or "google").lower()
        if site == "google":
            shortcut_store.learn(clean, intent="fast_cmd", slots={"cmd": "search for {q}"}, query=what, confidence=0.92)
        else:
            shortcut_store.learn(clean, intent="fast_cmd", slots={"cmd": f"search {{q}} on {site}"}, query=what, confidence=0.92)
        return
    mp = _PLAY.match(clean)
    if mp and mp.group(1).strip():
        what = mp.group(1).strip()
        site = (mp.group(2) or "youtube").lower()
        shortcut_store.learn(clean, intent="fast_cmd", slots={"cmd": f"play {{q}} on {site}"}, query=what, confidence=0.92)


async def _handle_routines(
    text: str,
    routine_store: Any | None,
    *,
    live: bool = True,
    recent_names: RecentNames | None = None,
    memory_store: Any | None = None,
    reminder_store: Any | None = None,
    history: Any | None = None,
    shortcut_store: Any | None = None,
    on_highlight: Callable[[str, dict[str, Any]], None] | None = None,
    on_confirm: Callable[[str], bool] | None = None,
) -> str | None:
    if routine_store is None:
        return None
    from . import routine_store as rt_mod

    clean = strip_wake(text).strip()
    saved = rt_mod.parse_save_routine(clean)
    if saved is not None:
        name, steps = saved
        out = routine_store.save(name, steps)
        if out.get("status") == "saved":
            return f"Saved routine '{out['name']}' with {len(out['steps'])} step(s)."
        return "Could not save that routine."
    if rt_mod.is_list_routines(clean):
        items = routine_store.list_all(limit=12)
        if not items:
            return "No saved routines yet."
        return "Saved routines: " + ", ".join(f"{r['name']} ({len(r['steps'])} steps)" for r in items) + "."
    del_name = rt_mod.parse_delete_routine(clean)
    if del_name:
        n = routine_store.delete(del_name)
        return f"Deleted routine '{del_name}'." if n else f"No routine named '{del_name}'."
    run_name = rt_mod.parse_run_routine(clean)
    if run_name:
        rt = routine_store.get(run_name)
        if rt is None:
            return f"No routine named '{run_name}'."
        routine_store.record_run(run_name)
        results: list[str] = []
        for step in rt["steps"]:
            res = await try_handle_fast(
                str(step),
                live=live,
                provider=None,
                recent_names=recent_names,
                memory_store=memory_store,
                reminder_store=reminder_store,
                history=history,
                shortcut_store=shortcut_store,
                routine_store=None,
                on_highlight=on_highlight,
                on_confirm=on_confirm,
                allow_screen_click=False,
            )
            results.append((res or f"skipped {step}").rstrip("."))
            await asyncio.sleep(0.25)
        return f"Ran routine '{rt['name']}': " + "; ".join(results)[:300] + "."
    return None


async def try_handle_fast(
    text: str,
    *,
    live: bool = True,
    provider: Any | None = None,
    recent_names: RecentNames | None = None,
    memory_store: Any | None = None,
    reminder_store: Any | None = None,
    history: Any | None = None,
    shortcut_store: Any | None = None,
    routine_store: Any | None = None,
    on_highlight: Callable[[str, dict[str, Any]], None] | None = None,
    on_confirm: Callable[[str], bool] | None = None,
    allow_screen_click: bool = True,
    _allow_semantic: bool = True,
) -> str | None:
    """Try fast deterministic/lightweight execution before the full Vision Brain loop.

    Returns a short user-facing reply when handled, or `None` to fall through to Brain.
    """
    raw = (text or "").strip()
    if not raw:
        return None

    # -1. Dictation shield: "type the words open Chrome in Notepad" MUST type literally, NEVER execute!
    from . import desktop_ops, nl_normalize

    dict_hit = nl_normalize.extract_dictation_target(raw)
    if dict_hit is not None:
        literal, target_app = dict_hit
        if not live:
            return f"Would type '{literal}'" + (f" in {target_app}." if target_app else ".")
        if sys.platform == "win32":
            if target_app:
                ok, msg = await asyncio.to_thread(app_launch.type_into_app, target_app, literal, full_utterance=raw)
                return f"Typed '{literal}' in {target_app}." if ok else (msg or f"Could not type into {target_app}.")
            await asyncio.to_thread(windows_layout.paste_text, literal, True)
        return f"Typed: {literal}"

    # Normalize fillers, politeness, British/American spellings, ASR slips & colloquial aliases
    norm_cmd = nl_normalize.normalize_command(raw) or raw
    if norm_cmd != raw and not re.search(r"[,;]", raw):
        raw = norm_cmd

    # 0. Persistent user memory & reminders work cross-platform and without an API key
    mem_reply = _handle_memory(raw, memory_store)
    if mem_reply is not None:
        return mem_reply
    rem_reply = _handle_reminders(raw, reminder_store)
    if rem_reply is not None:
        return rem_reply

    # 0.1 Extended desktop operator (categories A–J: window layout, safe file ops,
    # browser controls, dictation/edit keys, settings deep-links, battery/storage/memory, timers)
    ops_reply = await desktop_ops.try_handle_ops(
        raw,
        live=live,
        reminder_store=reminder_store,
        on_confirm=on_confirm,
    )
    if ops_reply is not None:
        return ops_reply

    # 0.25 Saved multi-step offline routines
    rt_reply = await _handle_routines(
        raw,
        routine_store,
        live=live,
        recent_names=recent_names,
        memory_store=memory_store,
        reminder_store=reminder_store,
        history=history,
        shortcut_store=shortcut_store,
        on_highlight=on_highlight,
        on_confirm=on_confirm,
    )
    if rt_reply is not None:
        return rt_reply

    if sys.platform != "win32" or not live:
        return None

    # 0.4 Quick undo ("undo that", "revert", "restore window")
    undo_reply = await _handle_undo(raw, history)
    if undo_reply is not None:
        return undo_reply

    # 0.5 Context follow-ups ("put that on the left", "search that on youtube instead", "open it again")
    fu_reply = await _handle_followup(raw, history)
    if fu_reply is not None:
        return fu_reply

    # 0.7 Window state controls ("minimize all windows", "minimize Chrome", "maximize", "close Notepad", "switch to VS Code")
    win_reply = await _handle_window_control(raw, history)
    if win_reply is not None:
        return win_reply

    # 0.8 Everyday system/media/navigation/clipboard shortcuts (volume, mute, scroll, screenshot, lock, reload, back, copy/paste, time/date)
    sys_reply = await _handle_system_actions(raw, history)
    if sys_reply is not None:
        return sys_reply

    # 1. Tiling intents & follow-ups ("open 4 browsers", "top left YouTube")
    tiled = await tile_intent.try_handle(raw, live=live)
    if tiled is not None:
        if sys.platform == "win32" and windows_layout.visible_cursor_enabled() and windows_layout.LAST_TILED:
            await asyncio.to_thread(windows_layout.glide_to_window, int(windows_layout.LAST_TILED[0]))
        return tiled

    # 2. Pure single-command helpers (tabs, global media, video keys, calc, YouTube, typing, files)
    for fn in (
        lambda: _handle_browser_tabs(raw, history),
        lambda: _handle_global_media(raw),
        lambda: _handle_media(raw),
        lambda: _handle_calc(raw),
        lambda: _handle_latest_video(raw, recent_names),
        lambda: _handle_open_channel(raw, recent_names),
        lambda: _handle_type_into(raw),
        lambda: _handle_open_file(raw),
    ):
        res = await fn()
        if res is not None:
            return res

    # 2.5 Deterministic AST command planner for complex multi-part workflows:
    # mixed 4-window corner layouts, multi-tab opens, minimize-then-open, calc+typing, navigate.
    from . import ast_planner

    plan = ast_planner.parse_ast(raw)
    if ast_planner.should_use_ast(plan):
        assert plan is not None
        return await ast_planner.execute_ast(
            plan,
            live=live,
            history=history,
            on_glide=_spawn_window_glide,
        )

    # 3. Chained spoken commands (no LLM!)
    chained = await _handle_chain(raw, history)
    if chained is not None:
        if history is not None:
            clauses = split(raw)
            parsed = [classify(c, allow_app_load=False) for c in clauses]
            for p in parsed:
                if p["kind"] == "web" and p.get("is_search"):
                    ms = _SEARCH.match(clauses[0]) if len(clauses) == 1 else None
                    q = ms.group(1).strip() if ms else p["label"].split(" on ")[0]
                    history.record("search", target=p["label"], query=q, url=p["urls"][0], hwnd=windows_layout.LAST_BROWSER_HWND, command=raw)
                elif p["kind"] in {"browser", "web", "app"}:
                    history.record(p["kind"], target=p["label"], hwnd=windows_layout.LAST_BROWSER_HWND if p["kind"] in {"browser", "web"} else 0, command=raw)
        _learn_parameterized(raw, shortcut_store)
        return chained

    # 4. Single "open <installed app>" (Win32 + UWP/Store via StartApps cache)
    open_m = _OPEN.match(strip_wake(raw).strip(" .!?,;"))
    if open_m and not re.search(r"\b(?:and|then|search|play|video|song|tab|browsers?|windows|side by side|file|document)\b", open_m.group(1), re.I):
        target = re.sub(r"^(?:the|my|a|an)\s+", "", open_m.group(1).strip(), flags=re.I)
        target = re.sub(r"\s+(?:app|application|program)$", "", target, flags=re.I)
        key = app_launch._norm(target)
        # Skip known websites unless user said "app"
        is_site = key in tile_intent.KNOWN and not re.search(r"\b(?:app|desktop|application)\b", raw, re.I)
        if not is_site and (
            key.removesuffix(" folder") in app_launch.FOLDERS
            or await asyncio.to_thread(app_launch.find, target)
        ):
            out = await asyncio.to_thread(app_launch.open_app, target)
            if out.get("status") == "opened":
                hwnd = int(out.get("hwnd") or 0)
                _spawn_window_glide(hwnd)
                if history is not None:
                    history.record("app", target=str(out.get("app") or target), hwnd=hwnd, command=raw)
                return f"Opening {out.get('app', target)}."

    # 4.5 Tier 3 Phase 2: Offline semantic paraphrase router (<5 ms, zero API key)
    if _allow_semantic:
        from . import local_router

        sem = local_router.route_semantic(strip_wake(raw))
        if sem is not None:
            canon_cmd, _score = sem
            if canon_cmd.lower() != strip_wake(raw).strip().lower():
                mapped = await try_handle_fast(
                    canon_cmd,
                    live=live,
                    provider=None,
                    recent_names=recent_names,
                    memory_store=memory_store,
                    reminder_store=reminder_store,
                    history=history,
                    shortcut_store=shortcut_store,
                    routine_store=None,
                    on_highlight=on_highlight,
                    on_confirm=on_confirm,
                    allow_screen_click=False,
                    _allow_semantic=False,
                )
                if mapped is not None:
                    return mapped

    # 4.7 Tier 3 Phase 1: Zero-LLM click / type-by-text (UIA -> WinRT OCR -> smooth cursor glide)
    from . import local_brain

    clean_local = strip_wake(raw).strip()
    type_req = local_brain.parse_type_request(clean_local)
    if type_req is not None:
        val, fld = type_req
        out = await asyncio.to_thread(
            local_brain.local_type_into,
            val,
            fld,
            live=live,
            on_highlight=on_highlight,
        )
        if out.get("ok"):
            return f"Typed into {out.get('label', fld)}."
        if out.get("blocked"):
            return str(out.get("error") or "Refused to type into that field.")

    click_target = local_brain.parse_click_request(clean_local)
    if click_target is not None:
        out = await asyncio.to_thread(
            local_brain.local_click,
            click_target,
            live=live,
            on_highlight=on_highlight,
            on_confirm=on_confirm,
        )
        if out.get("ok"):
            return f"Clicked {out.get('label', click_target)} ({out.get('via', 'local').upper()})."
        if out.get("blocked"):
            return f"Cancelled clicking {out.get('label', click_target)} (needs confirmation)."

    # 5. Two-stage vision screen click ("click the first video", "open the second one")
    if allow_screen_click and provider is not None:
        picked = await _handle_screen_pick(raw, provider, live=live)
        if picked is not None:
            return picked

    return None


async def try_handle_compound(
    text: str,
    *,
    provider: Any,
    handle_one: Callable[[str], Any],
) -> str | None:
    """Decompose a complex multi-part sentence via one LLM call and run openers in parallel."""
    if sys.platform != "win32" or provider is None or not looks_compound(text):
        return None
    cmds = await split_compound(text, provider)
    if len(cmds) < 2:
        return None

    openers = [c for c in cmds if _is_opener_cmd(c)]
    actions = [c for c in cmds if c not in openers]
    replies: list[str] = []

    if openers:
        done = await asyncio.gather(*(handle_one(c) for c in openers), return_exceptions=True)
        for c, r in zip(openers, done):
            if isinstance(r, BaseException) or r is None:
                replies.append(f"couldn't {c}")
            else:
                replies.append(str(r).rstrip("."))
        if actions:
            await asyncio.sleep(1.2)

    for c in actions:
        try:
            r = await handle_one(c)
            if r:
                replies.append(str(r).rstrip("."))
        except Exception:
            replies.append(f"couldn't {c}")

    if any(re.search(r"\bcalc(?:ulator)?\b", c, re.I) for c in cmds):
        hwnd = await asyncio.to_thread(windows_layout.find_window_exact, "Calculator")
        if hwnd:
            await asyncio.to_thread(windows_layout.focus_window, hwnd)

    if not replies:
        return None
    return "; ".join(replies)[:400] + "."
