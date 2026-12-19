"""Universal Windows app launcher (StartApps Win32 + UWP), spoken calculator, local file finder,
and safe typing into open apps (fresh blank tab guard for Windows 11 Notepad).

Adapted from Line's `app_launch.py` and `instant.py` helpers for TheZero.
"""

from __future__ import annotations

import ast
import json
import operator
import os
import re
import subprocess
import sys
import threading
import time
from pathlib import Path

_apps: list[dict[str, str]] = []
_loaded_at = 0.0
_lock = threading.Lock()
_warming = False

ALIASES: dict[str, str] = {
    "premiere": "premiere pro",
    "pr": "premiere pro",
    "photoshop": "photoshop",
    "ps": "photoshop",
    "after effects": "after effects",
    "ae": "after effects",
    "capcut": "capcut",
    "word": "word",
    "excel": "excel",
    "powerpoint": "powerpoint",
    "ppt": "powerpoint",
    "vs code": "visual studio code",
    "vscode": "visual studio code",
    "code": "visual studio code",
    "explorer": "file explorer",
    "files": "file explorer",
    "my files": "file explorer",
    "file manager": "file explorer",
    "alarm": "clock",
    "alarms": "clock",
    "timer": "clock",
    "webcam": "camera",
    "camera": "camera",
    "settings": "settings",
    "control panel": "control panel",
    "terminal": "terminal",
    "cmd": "command prompt",
    "calculator": "calculator",
    "calc": "calculator",
    "store": "microsoft store",
    "photos": "photos",
    "gallery": "photos",
    "mail": "mail",
    "outlook": "outlook",
    "teams": "teams",
    "task manager": "task manager",
    "snipping tool": "snipping tool",
    "notepad": "notepad",
    "paint": "paint",
    "chrome": "google chrome",
    "google chrome": "google chrome",
    "edge": "microsoft edge",
    "microsoft edge": "microsoft edge",
    "brave": "brave",
    "firefox": "firefox",
    "whatsapp": "whatsapp",
    "spotify": "spotify",
    "discord": "discord",
    "slack": "slack",
    "telegram": "telegram",
    "obs": "obs studio",
}

FOLDERS: dict[str, str] = {
    "downloads": "Downloads",
    "documents": "Documents",
    "desktop": "Desktop",
    "pictures": "Pictures",
    "videos": "Videos",
    "music": "Music",
}

_last_opened: dict[str, object] = {"name": "", "at": 0.0}
_last_sum: dict[str, object] = {"expr": "", "at": 0.0}


def available() -> bool:
    return sys.platform == "win32"


def _load() -> None:
    global _apps, _loaded_at, _warming
    if not available():
        return
    try:
        out = subprocess.run(
            [
                "powershell",
                "-NoProfile",
                "-Command",
                "Get-StartApps | Select-Object Name,AppID | ConvertTo-Json -Compress",
            ],
            capture_output=True,
            text=True,
            timeout=25,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        rows = json.loads(out.stdout or "[]")
        rows = rows if isinstance(rows, list) else [rows]
        parsed = [
            {"name": str(r["Name"]), "id": str(r["AppID"])}
            for r in rows
            if isinstance(r, dict) and r.get("Name") and r.get("AppID")
        ]
        with _lock:
            _apps = parsed
            _loaded_at = time.time()
    except Exception:
        pass
    finally:
        _warming = False


def warm() -> None:
    """Warm the Start-menu app list in a background daemon thread."""
    global _warming
    if not available():
        return
    with _lock:
        if _warming or (_apps and time.time() - _loaded_at < 3600):
            return
        _warming = True
    threading.Thread(target=_load, name="thezero-start-apps", daemon=True).start()


def _norm(s: str) -> str:
    return " ".join(re.sub(r"[^a-z0-9+ ]", " ", (s or "").lower()).split())


def find(name: str, *, allow_load: bool = True) -> dict[str, str] | None:
    """Return best Start-menu match for a spoken app name, or None."""
    if not _apps or time.time() - _loaded_at > 3600:
        if not allow_load:
            return None
        _load()
    q = ALIASES.get(_norm(name), _norm(name))
    words = q.split()
    if not words:
        return None
    best: dict[str, str] | None = None
    best_score = 0.0
    with _lock:
        snapshot = list(_apps)
    for app in snapshot:
        n = _norm(app["name"])
        nw = n.split()
        if n == q:
            score = 100.0
        elif all(w in nw for w in words):
            score = 50.0 - len(nw) + (5.0 if nw[: len(words)] == words else 0.0)
        elif len(q) >= 4 and n.startswith(q):
            score = 30.0 - len(nw)
        else:
            continue
        if any(bad in n for bad in ("uninstall", "readme", "help", "documentation", "release notes")):
            score -= 40.0
        if score > best_score:
            best, best_score = app, score
    return best if best_score > 0 else None


def open_app(name: str, *, reuse_window: bool = True) -> dict[str, object]:
    """Open an installed Windows app (Win32 or UWP/Store) or known user folder by name."""
    key = _norm(name)
    folder_key = key.removesuffix(" folder").strip()
    if folder_key in FOLDERS:
        path = os.path.join(os.path.expanduser("~"), FOLDERS[folder_key])
        if os.path.exists(path):
            os.startfile(path)
            return {"status": "opened", "app": f"{FOLDERS[folder_key]} folder", "path": path}
    if not available():
        return {"status": "failed", "error": "StartApps launch is only available on Windows."}
    app = find(name)
    if not app:
        return {"status": "not_found", "error": f"Could not find an installed app called {name!r}."}
    if reuse_window:
        try:
            from . import windows_layout

            hwnd = windows_layout.find_by_title(app["name"])
            if hwnd:
                windows_layout.bring_front(hwnd)
                _last_opened.update(name=app["name"], at=time.time())
                return {"status": "opened", "app": app["name"], "hwnd": hwnd, "reused": True}
        except Exception:
            pass
    subprocess.Popen(
        ["explorer.exe", f"shell:AppsFolder\\{app['id']}"],
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    _last_opened.update(name=app["name"], at=time.time())
    return {"status": "opened", "app": app["name"], "id": app["id"]}


# ---- Spoken arithmetic & Calculator ----

_OPS = [
    (r"\bmultiplied by\b|\btimes\b|\binto\b|\bx\b|×", "*"),
    (r"\bdivided by\b|\bover\b|÷", "/"),
    (r"\bplus\b|\badd\b", "+"),
    (r"\bminus\b|\bless\b", "-"),
    (r"\bpoint\b", "."),
]
_NUM = r"\d[\d,]*(?:\.\d+)?"
_OP_WORDS = r"(?:plus|add|minus|less|times|into|x|×|multiplied by|divided by|over|÷|\+|-|\*|/)"
_UNITS = {
    w: i
    for i, w in enumerate(
        "zero one two three four five six seven eight nine ten eleven twelve thirteen fourteen "
        "fifteen sixteen seventeen eighteen nineteen".split()
    )
}
_TENS = {
    w: 10 * i
    for i, w in enumerate("_ _ twenty thirty forty fifty sixty seventy eighty ninety".split())
    if w != "_"
}
_SCALES = {"hundred": 100, "thousand": 1000, "lakh": 100000, "lakhs": 100000, "million": 1000000}


def words_to_digits(text: str) -> str:
    """Convert spoken number words to digits (handles ASR slips like 'forty for' / 'twenty to')."""
    words = re.findall(r"\S+", text or "")
    out: list[str] = []
    i = 0
    while i < len(words):
        w = words[i].lower().strip(".,!?")
        if w in _UNITS or w in _TENS or (w in _SCALES and i + 1 < len(words)):
            total, cur, j = 0, 0, i
            while j < len(words):
                x = words[j].lower().strip(".,!?").replace("-", " ")
                parts = x.split()
                if len(parts) == 2 and parts[0] in _TENS and parts[1] in _UNITS:
                    cur += _TENS[parts[0]] + _UNITS[parts[1]]
                elif x in _UNITS:
                    cur += _UNITS[x]
                elif x in _TENS:
                    cur += _TENS[x]
                    nxt = words[j + 1].lower().strip(".,!?") if j + 1 < len(words) else ""
                    if nxt in ("for", "fore"):
                        cur += 4
                        j += 1
                    elif nxt in ("to", "too") and (
                        j + 2 >= len(words) or not re.match(r"\d|[a-z]+ty$", words[j + 2].lower())
                    ):
                        cur += 2
                        j += 1
                elif x in _SCALES:
                    cur = max(cur, 1) * _SCALES[x]
                    if _SCALES[x] >= 1000:
                        total, cur = total + cur, 0
                elif (
                    x == "and"
                    and j > i
                    and words[j - 1].lower().strip(".,!?") in _SCALES
                    and j + 1 < len(words)
                    and words[j + 1].lower().strip(".,!?") in {**_UNITS, **_TENS}
                ):
                    pass
                else:
                    break
                j += 1
            out.append(str(total + cur))
            i = j
        else:
            out.append(words[i])
            i += 1
    return " ".join(out)


def math_expr(words: str) -> str | None:
    """Turn '30 plus 44' into '30+44'; None when it isn't plain arithmetic."""
    e = (words or "").lower().replace(",", "")
    for pattern, op in _OPS:
        e = re.sub(pattern, op, e)
    e = re.sub(r"\s+", "", e)
    if re.fullmatch(r"[\d.()]+(?:[-+*/][\d.()]+)+", e):
        return e
    return None


def eval_expr(expr: str) -> str:
    """Safely evaluate a plain arithmetic expression with Python AST."""
    ops = {
        ast.Add: operator.add,
        ast.Sub: operator.sub,
        ast.Mult: operator.mul,
        ast.Div: operator.truediv,
    }

    def ev(node):
        if isinstance(node, ast.BinOp) and type(node.op) in ops:
            return ops[type(node.op)](ev(node.left), ev(node.right))
        if isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.USub):
            return -ev(node.operand)
        if isinstance(node, ast.Constant) and isinstance(node.value, (int, float)):
            return node.value
        raise ValueError("unsupported expression")

    try:
        v = float(ev(ast.parse(expr, mode="eval").body))
        return str(int(v)) if v.is_integer() else f"{v:.6g}"
    except Exception:
        return ""


def calc_expr(text: str) -> str | None:
    """Extract an arithmetic expression anywhere in a sentence."""
    t = words_to_digits((text or "").lower().replace(",", ""))
    verb = re.search(rf"\b(multiply|add|sum|subtract|divide)\s+({_NUM})\s+(by|and|with|from|to)\s+({_NUM})", t)
    if verb:
        v, a, _prep, b = verb.groups()
        return {
            "multiply": f"{a}*{b}",
            "add": f"{a}+{b}",
            "sum": f"{a}+{b}",
            "subtract": f"{b}-{a}",
            "divide": f"{a}/{b}",
        }[v]
    chain = re.search(rf"\(?\s*{_NUM}\s*\)?(?:\s*{_OP_WORDS}\s*\(?\s*{_NUM}\s*\)?)+", t)
    return math_expr(chain.group(0)) if chain else None


def remember_sum(expr: str) -> None:
    if expr:
        _last_sum.update(expr=expr, at=time.time())


def last_sum(max_age_s: float = 600.0) -> str:
    if _last_sum["expr"] and time.time() - float(_last_sum["at"]) < max_age_s:
        return str(_last_sum["expr"])
    return ""


def calculator_type(expr: str, *, move_to_main: bool = True) -> bool:
    """Open Calculator if needed, bring it forward, clear, and type `expr` + Enter."""
    if not available():
        return False
    from . import windows_layout

    hwnd = windows_layout.find_window_exact("Calculator") or windows_layout.find_by_title("Calculator")
    if not hwnd:
        open_app("calculator", reuse_window=False)
        hwnd = windows_layout.find_window_exact("Calculator", timeout=6.0) or windows_layout.find_by_title(
            "Calculator", timeout=2.0
        )
        time.sleep(0.55)
    if not hwnd:
        return False
    if move_to_main:
        windows_layout.onto_main_screen(hwnd)
    if not windows_layout.focus_window(hwnd):
        time.sleep(0.35)
        if not windows_layout.focus_window(hwnd):
            return False
    windows_layout.send_key("esc")
    windows_layout.type_text_fast(expr + "\n")
    _last_opened.update(name="Calculator", at=time.time())
    remember_sum(expr)
    return True


def calc_recent(max_age_s: float = 900.0) -> bool:
    if _last_opened["name"] == "Calculator" and time.time() - float(_last_opened["at"]) < max_age_s:
        return True
    if available():
        from . import windows_layout

        return bool(windows_layout.find_window_exact("Calculator"))
    return False


# ---- Local file finder ----

def find_local_file(name: str, *, max_depth: int = 2) -> str | None:
    """Return the newest file in common user folders matching every word of `name`."""
    home = Path.home()
    roots = [
        home / d
        for d in (
            "Desktop",
            "Documents",
            "Downloads",
            "Pictures",
            "Videos",
            "OneDrive/Desktop",
            "OneDrive/Documents",
        )
    ]
    want = [w for w in re.findall(r"[a-z0-9]+", (name or "").lower()) if w not in ("my", "the", "a", "an")]
    if not want:
        return None
    best: str | None = None
    best_t = 0.0
    for root in roots:
        if not root.is_dir():
            continue
        root_depth = str(root).count(os.sep)
        for dirpath, dirnames, files in os.walk(root):
            if dirpath.count(os.sep) - root_depth >= max_depth:
                dirnames[:] = []
            dirnames[:] = [d for d in dirnames if not d.startswith((".", "node_modules", "$", "__pycache__"))]
            for fname in files:
                low = fname.lower()
                if all(w in low for w in want):
                    full = os.path.join(dirpath, fname)
                    try:
                        mt = os.path.getmtime(full)
                    except OSError:
                        continue
                    if mt > best_t:
                        best, best_t = full, mt
    return best


def open_local_file(name: str) -> dict[str, str]:
    path = find_local_file(name)
    if not path:
        return {"status": "not_found", "error": f"Could not find a file matching {name!r}."}
    try:
        os.startfile(path)
        return {"status": "opened", "path": path, "name": Path(path).name}
    except OSError as exc:
        return {"status": "failed", "error": str(exc)}


# ---- Safe typing into apps (with Notepad blank-tab guard) ----

def type_into_app(app: str, text: str, *, full_utterance: str = "", paste_threshold: int = 24) -> tuple[bool, str]:
    """Focus `app` and type `text`; protects existing named files (opens blank tab in Notepad)."""
    if not available():
        return False, "Typing into apps is only available on Windows."
    from . import windows_layout

    hwnd = windows_layout.find_by_title(app, timeout=4.0)
    if not hwnd:
        # Try launching the app if it's installed
        opened = open_app(app)
        if opened.get("status") != "opened":
            return False, f"Could not find an open {app} window."
        hwnd = windows_layout.find_by_title(app, timeout=5.0)
        if not hwnd:
            return False, f"Opened {app} but could not find its window."

    title = windows_layout.window_title(hwnd)
    named = re.match(r"^\*?\s*([^\\/]+?\.\w{1,5})\s+-\s", title or "")
    ref_text = (full_utterance or text).lower()
    foreign = bool(named) and named.group(1).rsplit(".", 1)[0].lower() not in ref_text
    is_notepad = "notepad" in app.lower() or "notepad" in title.lower()
    if foreign and not is_notepad:
        return False, f"{app.title()} has {named.group(1)} open, so I didn't type into it."

    if not windows_layout.focus_window(hwnd):
        return False, f"Could not focus {app.title()}."
    time.sleep(0.20)
    if foreign and is_notepad:
        windows_layout.send_key("ctrl", "t")
        time.sleep(0.55)
        if not re.match(r"^\*?\s*untitled", windows_layout.window_title(hwnd).lower()):
            return False, "Opened a new Notepad tab, but couldn't confirm it was blank before typing."

    if len(text) >= paste_threshold and windows_layout.paste_text(text):
        return True, f"Typed it in {app.title()}."
    windows_layout.type_text_fast(text)
    return True, f"Typed it in {app.title()}."
