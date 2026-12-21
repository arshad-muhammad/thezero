"""Lightweight Windows UI Automation (UIA) + optional local CDP browser tab awareness.

Reuses `windows_uia._UIA` real COM methods (`_el_from_hwnd`, `_w_first`, `_w_next`,
`read_props`, `try_activate`, `release`, `close`) — zero extra dependencies:
- `active_tab_url(hwnd)` reads the address bar URL (`ValuePattern`).
- `list_tabs(hwnd)` enumerates `TabItem` (`AXTab`) controls (or local CDP on `127.0.0.1:9222`).
- `identify_tabs(hwnd)` returns structured tab metadata (selected, pinned, audible, muted, source).
- `find_tab(query, hwnd=0)` matches tabs by title words or ordinal (`first`, `second`, `last`).
- `switch_to_tab(query, hwnd=0)` activates via UIA `SelectionItemPattern` (with glide fallback).
- `pin_tab` / `unpin_tab` / `mute_tab` / `unmute_tab` invoke real Chrome context-menu items
  via UIA and **re-read tab state to verify** before claiming success.
- `close_tab(query, hwnd=0)` switches to the matched tab and presses `Ctrl+W` (never closes browser).
- `describe_tabs(hwnd=0)` returns a concise spoken/text summary.
"""

from __future__ import annotations

import ctypes
import json
import re
import sys
import threading
import time
import urllib.request
from ctypes import wintypes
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
_AUDIO_PLAYING_RE = re.compile(r"-\s*audio\s+playing\b", re.I)
_AUDIO_MUTED_RE = re.compile(r"-\s*(?:audio\s+)?muted\b", re.I)
_PINNED_RE = re.compile(r"(?:^|\b)pinned\b", re.I)

_TAB_LOCK = threading.Lock()
_LAST_TAB_OP: dict[str, float] = {}


@dataclass(frozen=True)
class BrowserTab:
    index: int
    title: str
    hwnd: int
    rect: tuple[int, int, int, int] = (0, 0, 0, 0)  # x, y, w, h
    selected: bool = False
    pinned: bool = False
    audible: bool = False
    muted: bool = False
    url: str = ""
    source: str = "uia"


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
    t = re.sub(r"\s*-\s*(?:Audio playing|Audio muted|Muted|Memory usage.*|Active tab|Pinned)$", "", t, flags=re.I)
    return t.strip()


def _parse_tab_flags(raw_name: str, rect: tuple[int, int, int, int]) -> tuple[bool, bool, bool]:
    """Return `(pinned, audible, muted)` from UIA tab name & width."""
    audible = bool(_AUDIO_PLAYING_RE.search(raw_name or ""))
    muted = bool(_AUDIO_MUTED_RE.search(raw_name or ""))
    pinned = bool(_PINNED_RE.search(raw_name or ""))
    # Pinned Chromium tabs have compact icon-only width (~40–58 px) on standard DPI.
    if not pinned and 16 <= rect[2] <= 58 and 18 <= rect[3] <= 52:
        pinned = True
    return pinned, audible, muted


def _cdp_list_tabs(port: int = 9222, timeout_s: float = 0.35) -> list[BrowserTab]:
    """Query local loopback Chrome DevTools Protocol (`127.0.0.1:9222/json/list`) if active."""
    try:
        req = urllib.request.Request(f"http://127.0.0.1:{int(port)}/json/list", method="GET")
        with urllib.request.urlopen(req, timeout=timeout_s) as resp:
            items = json.loads(resp.read().decode("utf-8", errors="replace"))
    except Exception:
        return []
    if not isinstance(items, list):
        return []
    tabs: list[BrowserTab] = []
    for row in items:
        if not isinstance(row, dict) or row.get("type") != "page":
            continue
        title = str(row.get("title") or "").strip()
        url = str(row.get("url") or "").strip()
        if not title and not url:
            continue
        tabs.append(
            BrowserTab(
                index=len(tabs),
                title=title or url,
                hwnd=0,
                url=url,
                source="cdp",
            )
        )
    return tabs


def _uia_walk_browser(
    hwnd: int,
    *,
    want_url: bool = False,
    want_tabs: bool = False,
    max_nodes: int = 450,
    max_depth: int = 14,
    time_budget_s: float = 0.35,
) -> tuple[str, list[BrowserTab]]:
    """Bounded BFS using the real `windows_uia._UIA` COM wrapper."""
    if sys.platform != "win32" or not hwnd:
        return "", []
    from .windows_uia import _UIA

    url = ""
    tabs: list[BrowserTab] = []
    deadline = time.monotonic() + max(0.05, time_budget_s)
    try:
        uia = _UIA()
    except Exception:
        return "", []

    queue: list[tuple[ctypes.c_void_p, int]] = []
    try:
        if not uia._walker.value:
            return "", []
        root = ctypes.c_void_p()
        if uia._el_from_hwnd(uia._uia, wintypes.HWND(int(hwnd)), ctypes.byref(root)) != 0 or not root.value:
            return "", []
        queue.append((root, 0))
        seen = 0
        while queue and seen < max_nodes and time.monotonic() < deadline:
            node, depth = queue.pop(0)
            seen += 1
            try:
                props = uia.read_props(node)
                if props.get("password"):
                    continue
                role = str(props.get("role") or "")
                raw_name = str(props.get("title") or "")
                if want_url and not url and role == "AXTextField" and _ADDRESS_HINT.search(raw_name):
                    val = str(props.get("value") or "").strip()
                    if val:
                        url = val
                elif want_tabs and role == "AXTab":
                    clean = _clean_tab_title(raw_name)
                    if clean and clean.lower() not in {"new tab", "close", "close tab", "tab search"}:
                        rect = (
                            int(props.get("x") or 0),
                            int(props.get("y") or 0),
                            int(props.get("w") or 0),
                            int(props.get("h") or 0),
                        )
                        pinned, audible, muted = _parse_tab_flags(raw_name, rect)
                        tabs.append(
                            BrowserTab(
                                index=len(tabs),
                                title=clean,
                                hwnd=hwnd,
                                rect=rect,
                                selected=bool(props.get("selected")),
                                pinned=pinned,
                                audible=audible,
                                muted=muted,
                                source="uia",
                            )
                        )
                if depth < max_depth and role not in {"AXDocument", "AXWebArea"}:
                    child = ctypes.c_void_p()
                    if uia._w_first(uia._walker, node, ctypes.byref(child)) == 0 and child.value:
                        cur = child
                        count = 0
                        while cur.value and count < 100:
                            queue.append((cur, depth + 1))
                            count += 1
                            nxt = ctypes.c_void_p()
                            if uia._w_next(uia._walker, cur, ctypes.byref(nxt)) != 0 or not nxt.value:
                                break
                            cur = nxt
            finally:
                uia.release(node)
        for rem, _d in queue:
            uia.release(rem)
    except Exception:
        return url, tabs
    finally:
        uia.close()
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
            all_tabs.append(
                BrowserTab(
                    index=len(all_tabs),
                    title=t.title,
                    hwnd=h,
                    rect=t.rect,
                    selected=t.selected,
                    pinned=t.pinned,
                    audible=t.audible,
                    muted=t.muted,
                    url=t.url,
                    source=t.source,
                )
            )
        if hwnd:
            break
    if not all_tabs and not hwnd:
        all_tabs = _cdp_list_tabs()
    return all_tabs


def identify_tabs(hwnd: int = 0) -> list[dict[str, Any]]:
    """Return structured tab info including index, title, url, selected, pinned, audible, muted."""
    return [
        {
            "index": t.index,
            "title": t.title,
            "hwnd": t.hwnd,
            "selected": t.selected,
            "pinned": t.pinned,
            "audible": t.audible,
            "muted": t.muted,
            "url": t.url,
            "source": t.source,
        }
        for t in list_tabs(hwnd)
    ]


def match_tab(tabs: list[BrowserTab], query: str) -> BrowserTab | None:
    """Pure matching helper: ordinal (`first`, `second`, `last`), `'current'`, or title match."""
    q = (query or "").strip().lower()
    if not tabs:
        return None
    if not q or q in {"this", "current", "active", "this tab", "current tab"}:
        sel = next((t for t in tabs if t.selected), None)
        return sel or tabs[0]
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


def _right_click_screen(x: int, y: int) -> bool:
    """Send a tagged right-click at physical screen `(x, y)`."""
    if sys.platform != "win32":
        return False
    try:
        from .windows import MOUSEEVENTF_RIGHTDOWN, MOUSEEVENTF_RIGHTUP, _mouse_input

        windows_layout.glide_cursor(x, y, dur=0.14, steps=10)
        sent = windows_layout._call_send_input([_mouse_input(MOUSEEVENTF_RIGHTDOWN)])
        time.sleep(0.04)
        sent += windows_layout._call_send_input([_mouse_input(MOUSEEVENTF_RIGHTUP)])
        return sent == 2
    except Exception:
        return False


def _context_menu_tab_op(
    op: str,
    query: str = "",
    hwnd: int = 0,
    *,
    menu_labels: tuple[str, ...],
    expected_attr: str,
    expected_val: bool,
) -> dict[str, Any]:
    """Right-click a browser tab, invoke its UIA context-menu item, and verify state changed."""
    if not windows_layout.available():
        return {"ok": False, "verified": False, "status": "unsupported", "error": "Tab actions require Windows."}

    dedup_key = f"{op}:{query.lower().strip()}"
    now = time.monotonic()
    with _TAB_LOCK:
        prev_t = _LAST_TAB_OP.get(dedup_key, 0.0)
        if (now - prev_t) < 0.6:
            return {"ok": False, "status": "deduplicated", "error": "Duplicate tab command ignored."}
        _LAST_TAB_OP[dedup_key] = now

    tab = find_tab(query, hwnd)
    if tab is None:
        return {"ok": False, "verified": False, "status": "not_found", "error": f"Could not find tab {query or 'current'!r}."}
    if tab.hwnd <= 0 or tab.rect[2] <= 0 or tab.rect[3] <= 0:
        return {"ok": False, "verified": False, "status": "no_rect", "error": f"Tab {tab.title!r} has no UIA coordinates."}
    if bool(getattr(tab, expected_attr)) == expected_val:
        return {
            "ok": True,
            "verified": True,
            "status": "already",
            "title": tab.title,
            "message": f"Tab '{tab.title}' is already {op.replace('_', ' ')}d." if op.endswith(("pin", "mute")) else f"Tab '{tab.title}' already matches.",
        }

    windows_layout.focus_window(tab.hwnd)
    windows_layout.remember_browser(tab.hwnd)
    cx = tab.rect[0] + tab.rect[2] // 2
    cy = tab.rect[1] + tab.rect[3] // 2
    if not _right_click_screen(cx, cy):
        return {"ok": False, "verified": False, "status": "failed", "error": "Could not open tab context menu."}
    time.sleep(0.16)

    from .windows_uia import invoke_uia_element

    invoked = None
    for lbl in menu_labels:
        invoked = invoke_uia_element(
            tab.hwnd,
            title=lbl,
            roles={"AXMenuItem"},
            time_budget_s=0.35,
        )
        if invoked is not None and invoked.get("invoked"):
            break
    if invoked is None or not invoked.get("invoked"):
        # Close context menu cleanly on failure
        windows_layout.send_key("esc")
        return {
            "ok": False,
            "verified": False,
            "status": "menu_item_not_found",
            "error": f"Could not find menu item ({' / '.join(menu_labels)}) in Chrome context menu.",
        }

    time.sleep(0.18)
    after = find_tab(tab.title, tab.hwnd)
    if after is not None and bool(getattr(after, expected_attr)) == expected_val:
        return {
            "ok": True,
            "verified": True,
            "status": "ok",
            "title": after.title,
            "message": f"{op.capitalize()}ped tab '{after.title}'.",
        }
    return {
        "ok": False,
        "verified": False,
        "status": "unverified",
        "title": tab.title,
        "error": f"Clicked '{menu_labels[0]}' on '{tab.title}', but could not verify the updated tab state.",
    }


def pin_tab(query: str = "", hwnd: int = 0) -> dict[str, Any]:
    return _context_menu_tab_op("pin", query, hwnd, menu_labels=("Pin",), expected_attr="pinned", expected_val=True)


def unpin_tab(query: str = "", hwnd: int = 0) -> dict[str, Any]:
    return _context_menu_tab_op("unpin", query, hwnd, menu_labels=("Unpin",), expected_attr="pinned", expected_val=False)


def mute_tab(query: str = "", hwnd: int = 0) -> dict[str, Any]:
    return _context_menu_tab_op(
        "mute",
        query,
        hwnd,
        menu_labels=("Mute site", "Mute tab"),
        expected_attr="muted",
        expected_val=True,
    )


def unmute_tab(query: str = "", hwnd: int = 0) -> dict[str, Any]:
    return _context_menu_tab_op(
        "unmute",
        query,
        hwnd,
        menu_labels=("Unmute site", "Unmute tab"),
        expected_attr="muted",
        expected_val=False,
    )


def switch_to_tab(query: str, hwnd: int = 0) -> dict[str, Any]:
    """Activate the tab matching `query` via UIA SelectionItemPattern (or click fallback)."""
    if not windows_layout.available():
        return {"ok": False, "error": "Tab switching is only available on Windows."}
    tab = find_tab(query, hwnd)
    if tab is None:
        return {"ok": False, "error": f"Could not find an open tab matching {query!r}."}
    if tab.hwnd <= 0:
        return {"ok": False, "error": f"Found tab {tab.title!r} via CDP, but no window handle to focus."}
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
            cx = tab.rect[0] + tab.rect[2] // 2
            cy = tab.rect[1] + tab.rect[3] // 2
            windows_layout.glide_cursor(cx, cy, dur=0.18, steps=12)
        return {"ok": True, "title": tab.title, "hwnd": tab.hwnd, "index": tab.index}
    return {"ok": False, "error": f"Found tab {tab.title!r}, but could not activate it."}


def close_tab(query: str, hwnd: int = 0) -> dict[str, Any]:
    """Switch to the tab matching `query` and close it with `Ctrl+W` (never closes the browser)."""
    if not windows_layout.available():
        return {"ok": False, "error": "Closing tabs is only available on Windows."}
    sw = switch_to_tab(query, hwnd)
    if not sw.get("ok"):
        return sw
    time.sleep(0.08)
    windows_layout.send_key("ctrl", "w")
    return {"ok": True, "title": sw.get("title", ""), "hwnd": sw.get("hwnd", 0)}


def describe_tabs(hwnd: int = 0, max_show: int = 8) -> str:
    """Short spoken/text summary of open tabs, flags (pinned/playing/muted), and active URL."""
    tabs = list_tabs(hwnd)
    candidates = _browser_hwnds(hwnd)
    url = active_tab_url(candidates[0]) if candidates else ""
    if not tabs:
        if not candidates:
            return "No browser window is open."
        title = windows_layout.window_title(candidates[0])
        return f"Open: {title} ({url})." if url else f"Open: {title}."
    names = []
    for t in tabs[:max_show]:
        flags = [f for f, on in (("pinned", t.pinned), ("playing", t.audible), ("muted", t.muted)) if on]
        suffix = f" [{', '.join(flags)}]" if flags else ""
        names.append(f"{t.title[:36]}{suffix}")
    more = f" and {len(tabs) - max_show} more" if len(tabs) > max_show else ""
    url_part = f" Active URL: {url}." if url else ""
    return f"{len(tabs)} open tab(s): " + ", ".join(names) + more + "." + url_part
