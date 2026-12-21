"""Phase 1 of Tier 3 local brain: zero-LLM click & type-by-text via UIA + WinRT OCR.

Works completely offline with zero API keys:
1. Searches the active window's UI Automation tree (`windows_uia.foreground_elements`),
   which always skips password fields.
2. Falls back to built-in Windows WinRT OCR (`capture.ocr.run_ocr` + `match_ocr_target`)
   when the control isn't exposed via UIA.
3. Checks `decide.local.risky()` BEFORE any click/type so destructive controls
   (Delete, Send, Pay, Submit, Remove, etc.) always require confirmation or refuse.
4. Highlights the target via `on_highlight` and smoothly glides the real cursor via
   `windows_layout.glide_click` / `glide_cursor`.
"""

from __future__ import annotations

import ctypes
import difflib
import io
import re
import sys
import threading
import time
from typing import Any, Callable

from ._win32 import ensure_dpi_aware
from .act import windows_layout
from .decide.local import risky
from .types import Frame

_ORDINALS: dict[str, int] = {
    "first": 1,
    "1st": 1,
    "second": 2,
    "2nd": 2,
    "third": 3,
    "3rd": 3,
    "fourth": 4,
    "4th": 4,
    "fifth": 5,
    "5th": 5,
    "last": -1,
}

_STOP_WORDS = frozenset(
    {
        "the",
        "a",
        "an",
        "on",
        "in",
        "of",
        "to",
        "at",
        "for",
        "button",
        "link",
        "icon",
        "menu",
        "option",
        "tab",
        "item",
        "box",
        "field",
        "input",
    }
)

_QUESTION_GUARD = re.compile(
    r"\b(?:why|how|what|who|when|where|explain|summar\w*|debug|keyerror|weather|schedule)\b",
    re.I,
)

_CLICK_RE = re.compile(
    r"^(?:please\s+)?(?:click|tap|press|hit|select|choose|push)\s+(?:on\s+)?(?:the\s+|my\s+)?(.+?)[.!?]*$",
    re.I,
)

_TYPE_RE = re.compile(
    r"^(?:please\s+)?(?:type|enter|write|put)\s+[\"']?(.+?)[\"']?\s+(?:in|into|inside|on)\s+(?:the\s+|my\s+)?(.+?)(?:\s+(?:box|field|input|bar))?[.!?]*$",
    re.I,
)

_CREDENTIAL_RE = re.compile(
    r"\b(?:pass(?:word|code|phrase)|pin|cvv|cvc|otp|2fa|token|secret|api\s*key|card\s*number|ssn)\b",
    re.I,
)

_SKIP_CLICK_TARGETS = frozenset(
    {
        "this",
        "that",
        "it",
        "here",
        "there",
        "this link",
        "that link",
        "back",
        "forward",
        "enter",
        "return",
        "escape",
        "esc",
        "space",
        "delete",
        "backspace",
        "tab",
    }
)


def _norm_words(text: str) -> list[str]:
    return [w for w in re.findall(r"[a-z0-9]+", (text or "").lower()) if w]


def parse_click_request(text: str) -> str | None:
    """Extract target label from `'click Settings'`, `'press OK'`, etc., or None."""
    raw = (text or "").strip()
    if not raw or _QUESTION_GUARD.search(raw):
        return None
    if re.search(r"\b(?:and|then)\b", raw, re.I):
        return None
    m = _CLICK_RE.match(raw)
    if not m:
        return None
    target = m.group(1).strip().strip("\"'")
    if not target or target.lower() in _SKIP_CLICK_TARGETS:
        return None
    # Skip key-combo presses like "press ctrl c"
    if re.match(r"^(?:ctrl|control|alt|shift|win|cmd|f\d{1,2})\b", target, re.I):
        return None
    if len(target.split()) > 6:
        return None
    return target


def parse_type_request(text: str) -> tuple[str, str] | None:
    """Extract `(value, field_label)` from `'type hello in Search'`, or None."""
    raw = (text or "").strip()
    if not raw or _QUESTION_GUARD.search(raw):
        return None
    m = _TYPE_RE.match(raw)
    if not m:
        return None
    value = m.group(1).strip()
    field = m.group(2).strip()
    if not value or not field:
        return None
    return value, field


_UIA_CACHE_TTL_S = 1.5
_UIA_CACHE_LOCK = threading.Lock()
_UIA_CACHE: dict[tuple[int, bool], tuple[float, list[dict[str, Any]]]] = {}


def clear_cache() -> None:
    """Clear the short-lived per-window UIA element cache."""
    with _UIA_CACHE_LOCK:
        _UIA_CACHE.clear()


def _score_candidate(query: str, label: str, role: str, *, prefer_inputs: bool = False) -> float:
    q_low = query.strip().lower()
    l_low = label.strip().lower()
    if not q_low or not l_low:
        return 0.0
    if prefer_inputs and role not in {"AXTextField", "AXComboBox", "AXDocument"}:
        return 0.0
    q_toks = [t for t in _norm_words(q_low) if t not in _ORDINALS and t not in _STOP_WORDS]
    if not q_toks:
        q_toks = [t for t in _norm_words(q_low) if t not in _ORDINALS]
    l_toks = set(_norm_words(l_low))
    if not q_toks or not l_toks:
        return 0.0

    score = 0.0
    if l_low == q_low:
        score = 1.0
    elif l_low.startswith(q_low):
        score = 0.90
    elif q_low in l_low:
        score = 0.80
    else:
        overlap = sum(1 for t in q_toks if t in l_toks)
        if overlap > 0:
            score = 0.45 + 0.35 * (overlap / len(q_toks))
            if len(l_toks) > len(q_toks) * 4:
                score -= 0.08
        else:
            # Fuzzy ASR-slip tolerance (e.g., "setings" -> "Settings", "downlods" -> "Downloads").
            best_sim = 0.0
            for qt in q_toks:
                if len(qt) < 4:
                    continue
                for lt in l_toks:
                    if len(lt) < 4:
                        continue
                    sim = difflib.SequenceMatcher(None, qt, lt).ratio()
                    if sim > best_sim:
                        best_sim = sim
            if best_sim >= 0.78:
                score = 0.48 + 0.30 * best_sim
            else:
                return 0.0
    if prefer_inputs and role == "AXTextField":
        score += 0.08
    elif not prefer_inputs and role in {"AXButton", "AXLink", "AXMenuItem", "AXTab", "AXCheckBox"}:
        score += 0.05
    return min(1.0, score)


def find_uia_target(
    query: str,
    hwnd: int = 0,
    *,
    prefer_inputs: bool = False,
    threshold: float = 0.55,
    elements_override: list[dict[str, Any]] | None = None,
) -> dict[str, Any] | None:
    """Find best matching visible UIA control in `hwnd` (physical screen coordinates)."""
    if elements_override is not None:
        els = elements_override
        origin_x, origin_y = 0, 0
    else:
        if sys.platform != "win32":
            return None
        from .act.windows_uia import foreground_elements

        ensure_dpi_aware()
        user32 = ctypes.WinDLL("user32", use_last_error=True)
        target_hwnd = int(hwnd or user32.GetForegroundWindow() or 0)
        if not target_hwnd:
            return None
        cache_key = (target_hwnd, bool(prefer_inputs))
        now = time.monotonic()
        els = None
        with _UIA_CACHE_LOCK:
            cached = _UIA_CACHE.get(cache_key)
            if cached is not None and (now - cached[0]) <= _UIA_CACHE_TTL_S:
                els = cached[1]
        if els is None:
            sw = int(user32.GetSystemMetrics(0) or 1920)
            sh = int(user32.GetSystemMetrics(1) or 1080)
            els = foreground_elements(
                frame_width=sw,
                frame_height=sh,
                screen_size=(sw, sh),
                hwnd=target_hwnd,
                include_static_text=not prefer_inputs,
                time_budget_s=0.35,
            )
            with _UIA_CACHE_LOCK:
                _UIA_CACHE[cache_key] = (now, els)
        origin_x, origin_y = 0, 0

    if not els:
        return None

    toks = _norm_words(query)
    ordinal = next((_ORDINALS[t] for t in toks if t in _ORDINALS), None)

    matches: list[tuple[float, dict[str, Any]]] = []
    for el in els:
        if el.get("enabled") is False:
            continue
        label = str(el.get("title") or el.get("label") or el.get("placeholder") or "").strip()
        role = str(el.get("role") or "")
        w = float(el.get("w") or 0.0)
        h = float(el.get("h") or 0.0)
        if not label or w <= 2 or h <= 2:
            continue
        sc = _score_candidate(query, label, role, prefer_inputs=prefer_inputs)
        if sc >= threshold:
            matches.append((sc, el))

    if not matches:
        return None

    if ordinal is not None and len(matches) > 1:
        ordered = sorted(
            (el for _, el in matches),
            key=lambda e: (round(float(e.get("y") or 0.0) / 24.0), float(e.get("x") or 0.0)),
        )
        idx = len(ordered) - 1 if ordinal == -1 else ordinal - 1
        if 0 <= idx < len(ordered):
            chosen = ordered[idx]
            best_score = 0.85
        else:
            return None
    else:
        matches.sort(key=lambda pair: pair[0], reverse=True)
        best_score, chosen = matches[0]

    x = float(chosen.get("x") or 0.0) + origin_x
    y = float(chosen.get("y") or 0.0) + origin_y
    w = float(chosen.get("w") or 0.0)
    h = float(chosen.get("h") or 0.0)
    return {
        "x": int(x + w / 2),
        "y": int(y + h / 2),
        "left": int(x),
        "top": int(y),
        "w": int(w),
        "h": int(h),
        "label": str(chosen.get("title") or chosen.get("label") or chosen.get("placeholder") or "").strip(),
        "role": str(chosen.get("role") or ""),
        "score": round(best_score, 3),
        "via": "uia",
    }


def _grab_window_frame(hwnd: int) -> tuple[Frame, int, int] | None:
    """Capture `hwnd` as a JPEG `Frame` along with physical `(ox, oy)` origin."""
    if sys.platform != "win32":
        return None
    from PIL import ImageGrab

    user32 = ctypes.WinDLL("user32", use_last_error=True)
    target = int(hwnd or user32.GetForegroundWindow() or 0)
    if not target:
        return None
    with windows_layout.PhysicalPixels():
        rect = (ctypes.c_long * 4)()
        if not user32.GetWindowRect(target, ctypes.byref(rect)):
            return None
        ox, oy, right, bottom = int(rect[0]), int(rect[1]), int(rect[2]), int(rect[3])
        if right - ox < 40 or bottom - oy < 40:
            return None
        img = ImageGrab.grab(bbox=(ox, oy, right, bottom), all_screens=True)
    buf = io.BytesIO()
    img.convert("RGB").save(buf, "JPEG", quality=88)
    return Frame(jpeg=buf.getvalue(), width=img.width, height=img.height, t=time.monotonic()), ox, oy


def find_ocr_target(
    query: str,
    hwnd: int = 0,
    *,
    frame_override: tuple[Frame, int, int] | None = None,
    recognize_file_fn: Callable[[str], dict[str, Any]] | None = None,
    threshold: float = 0.55,
) -> dict[str, Any] | None:
    """Find text target inside `hwnd` via local Windows WinRT OCR."""
    from .capture.ocr import match_ocr_target, run_ocr

    captured = frame_override if frame_override is not None else _grab_window_frame(hwnd)
    if captured is None:
        return None
    frame, ox, oy = captured
    res = run_ocr(frame, recognize_file_fn=recognize_file_fn)
    if res.error or not res.lines:
        return None
    hit = match_ocr_target(query, res, threshold=threshold)
    if hit is None:
        return None
    cx = ox + int(hit["x"])
    cy = oy + int(hit["y"])
    w = int(hit.get("w") or 40)
    h = int(hit.get("h") or 24)
    return {
        "x": cx,
        "y": cy,
        "left": cx - w // 2,
        "top": cy - h // 2,
        "w": w,
        "h": h,
        "label": str(hit.get("label") or query),
        "role": "ocr_text",
        "score": float(hit.get("score") or threshold),
        "via": "ocr",
    }


def _highlight(
    on_highlight: Callable[[str, dict[str, Any]], None] | None,
    hit: dict[str, Any],
    *,
    color: str = "#2563EB",
    prefix: str = "",
) -> None:
    if on_highlight is None:
        return
    try:
        on_highlight(
            "box",
            {"x": hit["left"], "y": hit["top"], "w": max(20, hit["w"]), "h": max(20, hit["h"]), "color": color},
        )
        lbl = f"{prefix}{hit['label']}"[:28]
        if lbl:
            on_highlight("label", {"x": hit["left"], "y": max(8, hit["top"] - 24), "text": lbl, "color": color})
    except Exception:
        pass


def local_click(
    query: str,
    *,
    hwnd: int = 0,
    live: bool = True,
    on_highlight: Callable[[str, dict[str, Any]], None] | None = None,
    on_confirm: Callable[[str], bool] | None = None,
    elements_override: list[dict[str, Any]] | None = None,
    frame_override: tuple[Frame, int, int] | None = None,
    recognize_file_fn: Callable[[str], dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Locate `query` locally via UIA -> WinRT OCR, safety-check, glide, and click."""
    hit = find_uia_target(query, hwnd=hwnd, elements_override=elements_override)
    if hit is None:
        hit = find_ocr_target(
            query,
            hwnd=hwnd,
            frame_override=frame_override,
            recognize_file_fn=recognize_file_fn,
        )
    if hit is None:
        return {"ok": False, "found": False, "error": f"Could not find {query!r} on screen."}

    label = hit["label"]
    if risky(label) or risky(query):
        _highlight(on_highlight, hit, color="#DC2626", prefix="Confirm: ")
        if on_confirm is None or not on_confirm(f"Click {label!r} ({hit['via'].upper()} local match)?"):
            return {
                "ok": False,
                "found": True,
                "blocked": True,
                "reason": "needs_confirmation",
                "label": label,
                "via": hit["via"],
            }

    _highlight(on_highlight, hit)
    if live:
        if windows_layout.visible_cursor_enabled():
            windows_layout.glide_click(hit["x"], hit["y"])
        else:
            windows_layout._send_tagged_move(hit["x"], hit["y"])
            windows_layout._send_tagged_click()
    return {"ok": True, "found": True, "label": label, "via": hit["via"], "x": hit["x"], "y": hit["y"]}


def local_type_into(
    value: str,
    field_label: str,
    *,
    hwnd: int = 0,
    live: bool = True,
    on_highlight: Callable[[str, dict[str, Any]], None] | None = None,
    elements_override: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Locate a non-password input field locally via UIA, glide to it, and enter `value`."""
    if _CREDENTIAL_RE.search(field_label):
        return {
            "ok": False,
            "found": False,
            "blocked": True,
            "reason": "credential_field_refused",
            "error": "Refused to type into a credential or password field.",
        }
    hit = find_uia_target(field_label, hwnd=hwnd, prefer_inputs=True, elements_override=elements_override)
    if hit is None:
        return {"ok": False, "found": False, "error": f"Could not find input field {field_label!r}."}
    if _CREDENTIAL_RE.search(hit["label"]):
        return {
            "ok": False,
            "found": True,
            "blocked": True,
            "reason": "credential_field_refused",
            "error": "Refused to type into a credential or password field.",
        }
    _highlight(on_highlight, hit)
    if live:
        if windows_layout.visible_cursor_enabled():
            windows_layout.glide_click(hit["x"], hit["y"])
        else:
            windows_layout._send_tagged_move(hit["x"], hit["y"])
            windows_layout._send_tagged_click()
        time.sleep(0.06)
        windows_layout.paste_text(value)
    return {"ok": True, "found": True, "label": hit["label"], "via": hit["via"], "x": hit["x"], "y": hit["y"]}
