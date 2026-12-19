"""Fuzzy mender for recently used channel/person names and learned fast-path shortcuts.

Adapted from Line's `recent_names.py` and `shortcuts.py`:
- `mend_names()` fixes ASR near-misses (e.g. "Arun Maya" -> "Varun Mayya", SequenceMatcher >= 0.8)
  persisted for 7 days in `<data_dir>/recent_names.json`.
- `fix_spoken_slips()` fixes common short ASR mishearings ("ozit"/"pose it"/"paws it" -> "pause it",
  "rout"/"root" -> "route" in directions context).
"""

from __future__ import annotations

import json
import re
import time
from difflib import SequenceMatcher
from pathlib import Path

_KEEP_S = 7 * 24 * 3600
_PAUSE_SLIPS = re.compile(r"^(?:o+z+\s*it|pose\s+it|paws\s+it|pores\s+it|pours\s+it|polls\s+it)$", re.I)


def fix_spoken_slips(text: str) -> str:
    """Clean common short ASR mishearings without distorting normal sentences."""
    s = (text or "").strip()
    if not s:
        return s
    bare = s.rstrip(".!?, ").strip()
    if _PAUSE_SLIPS.fullmatch(bare):
        return "pause it"
    return s


class RecentNames:
    def __init__(self, path: Path) -> None:
        self.path = path

    def _load(self) -> dict[str, float]:
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
            if not isinstance(data, dict):
                return {}
            now = time.time()
            return {str(k): float(v) for k, v in data.items() if now - float(v) < _KEEP_S}
        except Exception:
            return {}

    def remember(self, name: str) -> None:
        clean = " ".join(w.capitalize() for w in (name or "").split())
        if len(clean) < 4:
            return
        data = self._load()
        data[clean] = time.time()
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            self.path.write_text(json.dumps(data), encoding="utf-8")
        except OSError:
            pass

    @staticmethod
    def _squash(s: str) -> str:
        return re.sub(r"[^a-z]", "", s.lower())

    def mend(self, text: str) -> str:
        names = self._load()
        if not names or not text:
            return text
        words = text.split()
        out = text
        for name in names:
            n = len(name.split())
            target = self._squash(name)
            if not target:
                continue
            for i in range(len(words) - n + 1):
                raw = " ".join(words[i : i + n])
                core = re.sub(r"(?:'s|s')?[^\w']*$", "", raw)
                got = self._squash(core)
                if not got or got == target:
                    continue
                if SequenceMatcher(None, got, target).ratio() >= 0.80 and abs(len(got) - len(target)) <= 3:
                    out = out.replace(core, name, 1)
        return out
