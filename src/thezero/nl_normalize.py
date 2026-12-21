"""Natural-language alias, spelling, filler, ASR-slip & dictation normalizer.

Transforms diverse human phrasing into canonical intents BEFORE command routing:
- "Can you just, like, put the Chrome window away for a moment?" -> "minimize chrome"
- "Minimise the Google Chrome window" -> "minimize chrome"
- "Hide Notepad" -> "minimize notepad"
- "Send VS Code to the taskbar" -> "minimize code"
- "Bring everything back" -> "restore all windows"
- "Undo maximize" -> "restore"
- "I don't need Chrome right now" -> "minimize chrome"

Also provides a **dictation shield** (`extract_literal_dictation`) so:
- "type the words open Chrome" -> literal typing "open Chrome" (NEVER launches Chrome!)
"""

from __future__ import annotations

import re

_WAKE_RE = re.compile(
    r"^\s*(?:(?:hey|hi|hello|ok|okay|yo|hai)[\s,.!]*(?:the\s*zero|zero|thezero)\b|thezero\s*,)[,.!:\s]*",
    re.I,
)

# Polite / hedging prefixes & suffixes stripped cleanly (never destroys literal dictation).
_LEAD_POLITE = re.compile(
    r"^(?:(?:can|could|would|will)\s+you[\s,]+|please[\s,]+|kindly[\s,]+|just[\s,]+|like[\s,]+|uh+[\s,]+|um+[\s,]+|well[\s,]+|actually[\s,]+|go\s+ahead\s+and[\s,]+)+",
    re.I,
)
_TRAIL_POLITE = re.compile(
    r"[\s,.!]*(?:please|thanks|thank\s+you|for\s+a\s+(?:moment|second|sec|bit|minute)|right\s+now|at\s+the\s+moment|now|okay|ok|buddy|bro)[.!?]*$",
    re.I,
)

# British -> American spellings & frequent ASR typos.
_WORD_FIXES: dict[str, str] = {
    "minimise": "minimize",
    "minimised": "minimized",
    "minize": "minimize",
    "minmize": "minimize",
    "minimze": "minimize",
    "maximise": "maximize",
    "maximised": "maximize",
    "maxize": "maximize",
    "unminimise": "unminimize",
    "organise": "organize",
    "colour": "color",
    "favourite": "favorite",
    "analyse": "analyze",
    "recognise": "recognize",
    "summarise": "summarize",
    "centre": "center",
    "screnshot": "screenshot",
    "screeshot": "screenshot",
    "dowloads": "downloads",
    "downlods": "downloads",
    "calulator": "calculator",
    "calclator": "calculator",
    "notepd": "notepad",
    "chome": "chrome",
    "crome": "chrome",
    "exploror": "explorer",
    "fulscreen": "fullscreen",
    "volumn": "volume",
    "brightnes": "brightness",
    "blutooth": "bluetooth",
    "wi-fi": "wifi",
}

# Colloquial app synonyms -> canonical names.
APP_ALIASES: dict[str, str] = {
    "browser": "chrome",
    "the browser": "chrome",
    "my browser": "chrome",
    "web browser": "chrome",
    "google chrome": "chrome",
    "editor": "code",
    "the editor": "code",
    "my editor": "code",
    "code editor": "code",
    "visual studio code": "code",
    "vscode": "code",
    "vs code": "code",
    "file manager": "explorer",
    "files app": "explorer",
    "windows explorer": "explorer",
    "file explorer": "explorer",
    "notes app": "notepad",
    "text editor": "notepad",
    "music player": "spotify",
    "calc app": "calculator",
    "calc": "calculator",
    "winword": "word",
    "microsoft word": "word",
    "microsoft excel": "excel",
    "microsoft powerpoint": "powerpoint",
    "ms paint": "paint",
    "command prompt": "cmd",
    "windows terminal": "terminal",
    "control panel": "control panel",
}

# Dictation shield: explicit "type literally" requests MUST never be routed as commands!
_DICTATION_RE = re.compile(
    r"^(?:please\s+)?(?:dictate\s+|(?:type|write|dictate|insert)\s+(?:the\s+(?:words?|phrase|text|sentence)\s+|literally\s+))[\"']?(.+?)[\"']?[.!?]*$",
    re.I,
)

# Colloquial multi-word intent rewrites -> canonical commands.
_COLLOQUIAL_RULES: tuple[tuple[re.Pattern[str], str], ...] = (
    # Minimize all
    (
        re.compile(r"^(?:clear\s+(?:my\s+|the\s+)?screen|hide\s+all(?:\s+windows)?|hide\s+everything|minimize\s+everything|send\s+everything\s+to\s+(?:the\s+)?taskbar)$", re.I),
        "minimize all windows",
    ),
    # Restore all
    (
        re.compile(r"^(?:bring\s+everything\s+back|show\s+everything\s+again|restore\s+(?:my|all|the)\s+windows|unminimize\s+everything)$", re.I),
        "restore all windows",
    ),
    # Minimize single app: "put Chrome away", "send Chrome to the taskbar", "make Chrome disappear", "I don't need Chrome", "hide Notepad"
    (
        re.compile(r"^(?:put|stash|tuck)\s+(?:the\s+|my\s+)?(?P<app>.+?)(?:\s+window)?\s+away$", re.I),
        "minimize {app}",
    ),
    (
        re.compile(r"^send\s+(?:the\s+|my\s+)?(?P<app>.+?)(?:\s+window)?\s+to\s+(?:the\s+)?taskbar$", re.I),
        "minimize {app}",
    ),
    (
        re.compile(r"^make\s+(?:the\s+|my\s+)?(?P<app>.+?)(?:\s+window)?\s+disappear$", re.I),
        "minimize {app}",
    ),
    (
        re.compile(r"^i\s+(?:don'?t|do\s+not)\s+need\s+(?:the\s+|my\s+)?(?P<app>.+?)(?:\s+window)?$", re.I),
        "minimize {app}",
    ),
    (
        re.compile(r"^hide\s+(?:the\s+|my\s+)?(?P<app>.+?)(?:\s+window)?$", re.I),
        "minimize {app}",
    ),
    # Restore / undo maximize
    (
        re.compile(r"^(?:undo\s+maximize|unmaximize(?:\s+(?:this|the)\s+window)?|exit\s+maximize)$", re.I),
        "restore",
    ),
    (
        re.compile(r"^unmaximize\s+(?:the\s+|my\s+)?(?P<app>.+?)(?:\s+window)?$", re.I),
        "restore {app}",
    ),
    # Bring forward / focus
    (
        re.compile(r"^bring\s+(?:the\s+|my\s+)?(?P<app>.+?)(?:\s+window)?\s+(?:forward|up|to\s+(?:the\s+)?front)$", re.I),
        "switch to {app}",
    ),
    # Maximize active
    (
        re.compile(r"^make\s+(?:this|the\s+current|it)(?:\s+window)?\s+(?:bigger|full\s*size|maximized)$", re.I),
        "maximize",
    ),
    # Open colloquial requests
    (
        re.compile(r"^i\s+need\s+(?:the\s+|my\s+)?(?P<app>calculator|notepad|chrome|browser|explorer|editor|vs\s*code|terminal|settings|paint|word|excel|spotify)$", re.I),
        "open {app}",
    ),
    (
        re.compile(r"^(?:pull|bring|fire|pop)\s+up\s+(?:the\s+|my\s+)?(?P<app>.+)$", re.I),
        "open {app}",
    ),
    # Previous window
    (
        re.compile(r"^(?:go\s+back\s+to\s+(?:the\s+)?)?previous\s+(?:window|application|app)$", re.I),
        "previous window",
    ),
    # Browser aliases
    (
        re.compile(r"^bring\s+back\s+(?:the\s+)?last\s+closed\s+tab$", re.I),
        "reopen tab",
    ),
    (
        re.compile(r"^highlight\s+all$", re.I),
        "select all",
    ),
    (
        re.compile(r"^reverse\s+my\s+last\s+change$", re.I),
        "undo that",
    ),
)

# Never auto-rewrite short ambiguous strings into destructive actions!
_DANGEROUS_WORDS = frozenset({"delete", "remove", "erase", "format", "shutdown", "restart", "kill", "terminate", "empty"})


_DICTATION_IN_APP_RE = re.compile(
    r"^(?:please\s+)?(?:type|write|dictate|insert)\s+(?:the\s+(?:words?|phrase|text|sentence)\s+|literally\s+)[\"']?(.+?)[\"']?\s+(?:in|into|inside)\s+(?:the\s+)?([a-z][\w\s.+-]{1,28}?)(?:\s+app)?[.!?]*$",
    re.I,
)


def extract_dictation_target(text: str) -> tuple[str, str] | None:
    """Return `(literal_text, app_or_empty)` so `'type the words open Chrome in Notepad'` types literally."""
    raw = _WAKE_RE.sub("", (text or "").strip()).strip()
    m_app = _DICTATION_IN_APP_RE.match(raw)
    if m_app:
        return m_app.group(1).strip(), resolve_app_alias(m_app.group(2).strip())
    m = _DICTATION_RE.match(raw)
    if not m:
        return None
    val = m.group(1).strip()
    return (val, "") if val else None


def extract_literal_dictation(text: str) -> str | None:
    """Return literal text when the user explicitly dictates words to type (never execute!)."""
    hit = extract_dictation_target(text)
    return hit[0] if hit is not None else None


def resolve_app_alias(name: str) -> str:
    low = " ".join((name or "").strip().lower().split())
    return APP_ALIASES.get(low, low)


def fix_spelling(text: str) -> str:
    """Normalize British/American spellings and common ASR slips token-by-token."""
    out: list[str] = []
    for tok in (text or "").split():
        low = tok.lower().strip(".,!?;:")
        punct = tok[len(tok.rstrip(".,!?;:")) :]
        fixed = _WORD_FIXES.get(low)
        out.append((fixed + punct) if fixed else tok)
    return " ".join(out)


def normalize_command(text: str) -> str:
    """Strip fillers/politeness, fix spellings/ASR slips, resolve aliases & colloquial intents."""
    raw = _WAKE_RE.sub("", (text or "").strip()).strip()
    if not raw:
        return ""
    # Strip hedges/politeness iteratively
    s = raw
    for _ in range(3):
        nxt = _LEAD_POLITE.sub("", s).strip()
        nxt = _TRAIL_POLITE.sub("", nxt).strip()
        if nxt == s:
            break
        s = nxt
    s = fix_spelling(s)
    s_clean = s.strip(" .,;!?")
    if not s_clean:
        return ""

    # Safety: never rewrite ambiguous utterances mentioning dangerous verbs.
    low_toks = set(re.findall(r"[a-z]+", s_clean.lower()))
    if low_toks & _DANGEROUS_WORDS:
        return s_clean

    for rx, template in _COLLOQUIAL_RULES:
        m = rx.match(s_clean)
        if not m:
            continue
        groups = {k: resolve_app_alias(v) for k, v in m.groupdict().items() if v}
        return template.format(**groups).strip()

    # Resolve inline trailing app alias for simple verbs (e.g., "minimize my browser" -> "minimize chrome")
    vm = re.match(r"^(minimize|maximize|restore|close|open|launch|focus|switch\s+to)\s+(.+)$", s_clean, re.I)
    if vm:
        verb = vm.group(1).lower()
        raw_target = vm.group(2).strip()
        if raw_target.lower() not in {"all windows", "all", "everything", "this window", "this tab"}:
            cleaned_t = re.sub(r"^(?:the|my)\s+", "", raw_target, flags=re.I)
            cleaned_t = re.sub(r"\s+(?:window|app|application)$", "", cleaned_t, flags=re.I).strip()
            target = resolve_app_alias(cleaned_t)
            return f"{verb} {target}"
        return f"{verb} {raw_target.lower()}"

    return s_clean
