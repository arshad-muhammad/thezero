"""Lightweight Windows UI Automation (UIA) browser tab & URL awareness.

Zero extra dependencies (reuses `windows_uia._UIA` ctypes COM wrapper):
- `active_tab_url(hwnd)` reads the address bar URL (`ValuePattern`).
- `list_tabs(hwnd)` enumerates `TabItem` (`50019` / `AXTab`) controls across Chromium & Firefox.
- `find_tab(query, hwnd=0)` matches tabs by title substring/words or ordinal (`first`, `second`, `last`).
- `switch_to_tab(query, hwnd=0)` activates a matching tab via UIA `SelectionItemPattern.Select()`
  (falling back to clicking its centre) and remembers the browser window.
- `describe_tabs(hwnd=0)` returns a concise summary of open tabs for voice/text Q&A.
"""

from __future__ import annotations

import ctypes
import re
import sys
import time
from dataclasses import dataclass
from typing import Any

from . import windows_layout

_ORDINALS: dict[str, int] = {
    "first": 0,
    "1st": 0,
    "one": 0,
    "second": 1,
    "2nd": 1,
    "two": 1,
    "third": 2,
    "3rd": 2,
    "three": 2,
    "fourth": 3,
    "4th": 3,
    "four": 3,
    "fifth": 4,
    "5th": 4,
    "five": 4,
    "sixth": 5,
    "6th": 5,
    "last": -1,
}

_ADDRESS_HINT = re.compile(r"address|url|search\s+or\s+enter|search\s+with", re.I)


@dataclass(frozen=True)
class BrowserTab:
    index: int
    title: str
    hwnd: int
    rect: tuple[int, int, int, int] = (0, 0, 0, 0)  # x, y, w, h
    selected: bool = False


def _browser_hwnds(hwnd: int = 0) -> list[int]:
    if not windows_layout.available():
        return []
    if hwnd and windows_layout._is_valid_window(hwnd):
        return [hwnd]
    out: list[int] = []
    if windows_layout._is_valid_window(windows_layout.LAST_BROWSER_HWND):
        if windows_layout.is_browser_title(windows_layout.window_title(windows_layout.LAST_BROWSER_HWND)):
            out.append(windows_layout.LAST_BROWSER_HWND)
    for h, title in windows_layout.visible_windows():
        if h not in out and not windows_layout.is_tool_window(h) and windows_layout.is_browser_title(title):
            out.append(h)
    return out


def _clean_tab_title(raw: str) -> str:
    t = (raw or "").strip()
    t = re.sub(r"\s*-\s*(?:Audio playing|Memory usage.*|Active tab)$", "", t, flags=re.I)
    return t.strip()


def _uia_walk_browser(
    hwnd: int,
    *,
    want_url: bool = False,
    want_tabs: bool = False,
    max_nodes: int = 350,
    max_depth: int = 12,
    time_budget_s: float = 0.25,
) -> tuple[str, list[BrowserTab]]:
    """Bounded BFS inside a browser window for its address bar URL and/or tab strip items."""
    if sys.platform != "win32" or not hwnd:
        return "", []
    from .windows_uia import _UIA

    url = ""
    tabs: list[BrowserTab] = []
    deadline = time.monotonic() + max(0.05, time_budget_s)
    uia = _UIA()
    try:
        root = uia.element_from_hwnd(hwnd)
        if not root:
            return "", []
        queue: list[tuple[ctypes.c_void_p, int]] = [(root, 0)]
        seen = 0
        while queue and seen < max_nodes and time.monotonic() < deadline:
            el, depth = queue.pop(0)
            seen += 1
            try:
                role = uia.control_role(el)
                name = uia.name(el)
                if want_url and not url and role == "AXTextField" and _ADDRESS_HINT.search(name):
                    val = uia.value(el).strip()
                    if val:
                        url = val
                elif want_tabs and role == "AXTab":
                    clean = _clean_tab_title(name)
                    if clean and clean.lower() not in {"new tab", "close", "close tab", "tab search"}:
                        rect = uia.bounding_rect(el) or (0, 0, 0, 0)
                        tabs.append(
                            BrowserTab(
                                index=len(tabs),
                                title=clean,
                                hwnd=hwnd,
                                rect=rect,
                                selected=bool(uia.is_selected(el)),
                            )
                        )
                if depth < max_depth and role not in {"AXDocument", "AXWebArea"}:
                    for child in uia.children(el):
                        queue.append((child, depth + 1))
            finally:
                uia.release(el)
        for rem, _d in queue:
            uia.release(rem)
    except Exception:
        return url, tabs
    return url, tabs


def active_tab_url(hwnd: int = 0) -> str:
    """Return the active tab's address-bar URL for `hwnd` (or the active browser)."""
    candidates = _browser_hwnds(hwnd)
    if not candidates:
        return ""
    url, _tabs = _uia_walk_browser(candidates[0], want_url=True, want_tabs=False)
    return url


def list_tabs(hwnd: int = 0) -> list[BrowserTab]:
    """List open tabs for `hwnd` (or all visible browsers if `hwnd == 0`)."""
    all_tabs: list[BrowserTab] = []
    for h in _browser_hwnds(hwnd):
        _url, tabs = _uia_walk_browser(h, want_url=False, want_tabs=True)
        for t in tabs:
            all_tabs.append(BrowserTab(index=len(all_tabs), title=t.title, hwnd=h, rect=t.rect, selected=t.selected))
        if hwnd:
            break
    return all_tabs


def match_tab(tabs: list[BrowserTab], query: str) -> BrowserTab | None:
    """Pure matching helper: ordinal (`first`, `second`, `last`) or token/substring match."""
    q = (query or "").strip().lower()
    if not q or not tabs:
        return None
    q_clean = re.sub(r"\b(?:the|my|a|tab|window|page)\b", " ", q).strip()
    q_clean = re.sub(r"\s+", " ", q_clean)
    if q_clean in _ORDINALS:
        idx = _ORDINALS[q_clean]
        if idx == -1:
            return tabs[-1]
        return tabs[idx] if 0 <= idx < len(tabs) else None
    if q_clean.isdigit():
        idx = int(q_clean) - 1
        return tabs[idx] if 0 <= idx < len(tabs) else None
    # Exact substring first, then all-token overlap
    for t in tabs:
        if q_clean and q_clean in t.title.lower():
            return t
    tokens = [w for w in re.findall(r"[a-z0-9]+", q_clean) if len(w) >= 2]
    if not tokens:
        return None
    best: BrowserTab | None = None
    best_score = 0
    for t in tabs:
        tl = t.title.lower()
        score = sum(1 for w in tokens if w in tl)
        if score > best_score:
            best, best_score = t, score
    return best if best_score > 0 else None


def find_tab(query: str, hwnd: int = 0) -> BrowserTab | None:
    tabs = list_tabs(hwnd)
    return match_tab(tabs, query)


def switch_to_tab(query: str, hwnd: int = 0) -> dict[str, Any]:
    """Activate the tab matching `query` via UIA SelectionItemPattern (or click fallback)."""
    if not windows_layout.available():
        return {"ok": False, "error": "Tab switching is only available on Windows."}
    tab = find_tab(query, hwnd)
    if tab is None:
        return {"ok": False, "error": f"Could not find an open tab matching {query!r}."}
    windows_layout.focus_window(tab.hwnd)
    windows_layout.remember_browser(tab.hwnd)
    activated = False
    try:
        from .windows_uia import invoke_uia_element

        res = invoke_uia_element(tab.hwnd, title=tab.title, roles={"AXTab"}, time_budget_s=0.30)
        activated = res is not None
    except Exception:
        activated = False
    if not activated and tab.rect[2] > 0 and tab.rect[3] > 0:
        cx = tab.rect[0] + tab.rect[2] // 2
        cy = tab.rect[1] + tab.rect[3] // 2
        windows_layout.glide_click(cx, cy, dur=0.14)
        activated = True
    if activated:
        if tab.rect[2] > 0 and tab.rect[3] > 0 and windows_layout.visible_cursor_enabled():
            # If UIA switched the tab directly, still glide the pointer to it when enabled.
            cx = tab.rect[0] + tab.rect[2] // 2
            cy = tab.rect[1] + tab.rect[3] // 2
            windows_layout.glide_cursor(cx, cy, dur=0.18, steps=12)
        return {"ok": True, "title": tab.title, "hwnd": tab.hwnd, "index": tab.index}
    return {"ok": False, "error": f"Found tab {tab.title!r}, but could not activate it."}


def close_tab(query: str, hwnd: int = 0) -> dict[str, Any]:
    """Switch to the tab matching `query` and close it with `Ctrl+W`."""
    if not windows_layout.available():
        return {"ok": False, "error": "Closing tabs is only available on Windows."}
    sw = switch_to_tab(query, hwnd)
    if not sw.get("ok"):
        return sw
    time.sleep(0.08)
    windows_layout.send_key("ctrl", "w")
    return {"ok": True, "title": sw.get("title", ""), "hwnd": sw.get("hwnd", 0)}


def describe_tabs(hwnd: int = 0, max_show: int = 8) -> str:
    """Short spoken/text summary of open tabs and active URL."""
    candidates = _browser_hwnds(hwnd)
    if not candidates:
        return "No browser window is open."
    url = active_tab_url(candidates[0])
    tabs = list_tabs(hwnd)
    if not tabs:
        title = windows_layout.window_title(candidates[0])
        if url:
            return f"Open: {title} ({url})."
        return f"Open: {title}."
    names = [t.title[:40] for t in tabs[:max_show]]
    more = f" and {len(tabs) - max_show} more" if len(tabs) > max_show else ""
    url_part = f" Active URL: {url}." if url else ""
    return f"{len(tabs)} open tab(s): " + ", ".join(names) + more + "." + url_part
