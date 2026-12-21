"""Phase 2 of Tier 3 local brain: pure-Python offline semantic intent router (<5 ms).

Matches natural paraphrased spoken commands to canonical fast-path intents using
weighted word + character 3-gram cosine similarity — zero external dependencies,
zero network calls, and strict negative guards so open-ended questions always
fall through to the Vision Brain.
"""

from __future__ import annotations

import math
import re
from collections import Counter

_QUESTION_GUARD = re.compile(
    r"\b(?:why|how|what\s+is|what's|who|when|where|explain|summar\w*|debug|keyerror|weather|schedule|email|mail|pdf|error)\b",
    re.I,
)

# Canonical fast-path command -> representative natural paraphrases
PROTOTYPES: dict[str, tuple[str, ...]] = {
    "open chrome": (
        "bring up my browser",
        "launch the web browser",
        "fire up chrome",
        "pull up google chrome",
        "start my browser",
    ),
    "open a new tab": (
        "pop up a new tab",
        "give me another tab",
        "start a fresh tab",
        "create a blank tab",
        "add one more tab",
    ),
    "which tabs are open": (
        "show me my open tabs",
        "list my browser tabs",
        "what pages are open",
        "tell me what tabs i have",
    ),
    "open 2 browsers": (
        "split screen in half",
        "arrange two browser windows",
        "two browsers side by side",
        "put two windows side by side",
    ),
    "open 4 browsers": (
        "divide screen into four",
        "four way split",
        "split my screen into four browsers",
        "four browser grid",
    ),
    "open downloads": (
        "check my downloads",
        "open my downloads folder",
        "show downloaded files",
        "bring up downloads",
    ),
    "open notepad": (
        "open the text editor",
        "launch notes app",
        "bring up notepad",
        "start a blank note",
    ),
    "open calculator": (
        "pull up the calculator",
        "i need a calculator",
        "bring up calc",
        "launch calculator app",
    ),
    "undo that": (
        "take me back a step",
        "undo the last change",
        "put it back",
        "reverse what you just did",
    ),
    "next song": (
        "skip this song",
        "play the next track",
        "next music track",
        "skip track",
    ),
    "previous track": (
        "go back a song",
        "replay previous track",
        "last song please",
        "previous music track",
    ),
    "mute": (
        "mute the sound",
        "silence audio",
        "kill the audio",
        "turn off sound",
    ),
    "pause music": (
        "pause the song",
        "hold the music",
        "pause playback",
        "stop playing song",
    ),
    "zoom in": (
        "make text bigger",
        "zoom in on page",
        "enlarge the page",
    ),
    "zoom out": (
        "make text smaller",
        "zoom out on page",
        "shrink the page",
    ),
    "turn up the volume": (
        "increase volume",
        "make it louder",
        "volume up",
        "raise the volume",
    ),
    "turn down the volume": (
        "decrease volume",
        "make it quieter",
        "volume down",
        "lower the volume",
    ),
    "reload": (
        "refresh this page",
        "reload the page",
        "hit refresh",
    ),
    "go back": (
        "navigate back",
        "previous page",
        "go to the previous page",
    ),
    "go forward": (
        "navigate forward",
        "next page",
        "go to the next page",
    ),
    "close that tab": (
        "shut this tab",
        "close current tab",
        "dismiss this tab",
    ),
}

_STOP = frozenset({"the", "my", "a", "an", "please", "to", "on", "in", "for", "of", "this", "that", "it", "me"})


def _raw_tokens(text: str) -> list[str]:
    clean = re.sub(r"[^a-z0-9\s]", " ", (text or "").lower())
    return clean.split()


def _build_idf() -> dict[str, float]:
    docs: list[set[str]] = []
    for cmd, phrases in PROTOTYPES.items():
        bag: set[str] = set(_raw_tokens(cmd))
        for p in phrases:
            bag.update(_raw_tokens(p))
        docs.append(bag)
    n = len(docs)
    df: Counter[str] = Counter()
    for d in docs:
        for tok in d:
            df[tok] += 1
    return {tok: math.log((n + 1.0) / (count + 1.0)) + 1.0 for tok, count in df.items()}


_IDF: dict[str, float] = _build_idf()


def _features(text: str) -> Counter[str]:
    clean = re.sub(r"[^a-z0-9\s]", " ", (text or "").lower())
    clean = " ".join(clean.split())
    if not clean:
        return Counter()
    feats: Counter[str] = Counter()
    for w in clean.split():
        idf = _IDF.get(w, 2.0)
        mult = 0.35 if w in _STOP else 1.0
        feats[f"w:{w}"] += 2.0 * idf * mult
    padded = f" {clean} "
    for i in range(max(0, len(padded) - 2)):
        feats[f"c:{padded[i : i + 3]}"] += 0.30
    return feats


def _cosine(a: Counter[str], b: Counter[str]) -> float:
    if not a or not b:
        return 0.0
    common = set(a) & set(b)
    if not common:
        return 0.0
    dot = sum(a[k] * b[k] for k in common)
    na = math.sqrt(sum(v * v for v in a.values()))
    nb = math.sqrt(sum(v * v for v in b.values()))
    return dot / (na * nb) if na and nb else 0.0


# Pre-compute prototype feature vectors once at import time.
_INDEX: list[tuple[str, list[Counter[str]]]] = [
    (cmd, [_features(cmd), *(_features(p) for p in phrases)]) for cmd, phrases in PROTOTYPES.items()
]


def route_semantic(
    text: str,
    *,
    min_score: float = 0.56,
    min_margin: float = 0.08,
) -> tuple[str, float] | None:
    """Return `(canonical_command, score)` for high-confidence paraphrases, else `None`."""
    raw = (text or "").strip()
    if not raw or len(raw.split()) > 10:
        return None
    if _QUESTION_GUARD.search(raw) or raw.endswith("?"):
        return None
    q = _features(raw)
    if not q:
        return None

    scored: list[tuple[float, str]] = []
    for cmd, vecs in _INDEX:
        best = max(_cosine(q, v) for v in vecs)
        scored.append((best, cmd))
    scored.sort(reverse=True)
    top_score, top_cmd = scored[0]
    second_score = scored[1][0] if len(scored) > 1 else 0.0
    if top_score >= min_score and (top_score - second_score) >= min_margin:
        return top_cmd, round(top_score, 3)
    return None
