"""Browser search-result & visible-link intelligence (Chrome, Edge, Firefox).

Uses the real `windows_uia._UIA` COM wrapper (with optional CDP fallback) to:
- Identify visible search results / main content links while filtering out nav chrome.
- Open the first, second, third, or last result (in-place or in a new tab via Ctrl+Click).
- Support "go back and open the third one" by returning to the previous page,
  re-perceiving the links, and opening the requested ordinal.
- Verify that the active window/tab title or URL actually changed before claiming success.
"""

from __future__ import annotations

import ctypes
import re
import sys
import time
from ctypes import wintypes
from dataclasses import dataclass
from typing import Any, Callable

from . import browser_tabs, windows_layout

_ORDINALS: dict[str, int] = {
    "first": 1,
    "1st": 1,
    "top": 1,
    "one": 1,
    "second": 2,
    "2nd": 2,
    "two": 2,
    "third": 3,
    "3rd": 3,
    "three": 3,
    "fourth": 4,
    "4th": 4,
    "four": 4,
    "fifth": 5,
    "5th": 5,
    "five": 5,
    "last": -1,
}

_CHROME_SKIP_TEXT = frozenset(
    {
        "skip to main content",
        "accessibility help",
        "accessibility feedback",
        "sign in",
        "settings",
        "quick settings",
        "tools",
        "all",
        "images",
        "videos",
        "news",
        "shopping",
        "maps",
        "books",
        "flights",
        "finance",
        "more",
        "filters",
        "privacy",
        "terms",
        "help",
        "send feedback",
        "next",
        "previous",
        "google",
        "search",
        "clear",
        "dark theme",
        "safe search",
        "safesearch",
        "ad",
        "sponsored",
    }
)

_RESULT_REQ_RE = re.compile(
    r"^(?:please\s+)?(?:(?P<back>go\s+back\s+and\s+))?(?:open|click|tap|visit|select|follow)\s+"
    r"(?:the\s+)?(?P<ord>first|1st|top|second|2nd|third|3rd|fourth|4th|fifth|5th|last|\d+(?:st|nd|rd|th)?)"
    r"(?:\s+(?:search\s+)?(?:result|link|one|item|entry|article))?"
    r"(?:\s+(?P<newtab>in\s+a\s+new\s+tab))?"
    r"(?:\s+in\s+(?:chrome|edge|firefox|the\s+browser|my\s+browser))?[.!?]*$",
    re.I,
)
_READ_RESULTS_RE = re.compile(
    r"^(?:please\s+)?(?:read|list|show|what\s+are)\s+(?:the\s+)?(?:visible\s+)?(?:search\s+)?results[.?!]*$",
    re.I,
)


@dataclass(frozen=True)
class SearchResultLink:
    index: int  # 1-based visual order
    title: str
    hwnd: int
    rect: tuple[int, int, int, int] = (0, 0, 0, 0)  # x, y, w, h
    url: str = ""

    @property
    def center(self) -> tuple[int, int]:
        return self.rect[0] + self.rect[2] // 2, self.rect[1] + self.rect[3] // 2


def parse_result_request(text: str) -> dict[str, Any] | None:
    """Parse `'open the first link'`, `'go back and open the third one'`, etc."""
    clean = (text or "").strip()
    if _READ_RESULTS_RE.match(clean):
        return {"action": "read"}
    m = _RESULT_REQ_RE.match(clean)
    if not m:
        return None
    raw_ord = (m.group("ord") or "first").lower()
    if raw_ord in _ORDINALS:
        ordinal = _ORDINALS[raw_ord]
    else:
        digits = re.sub(r"[^\d]", "", raw_ord)
        ordinal = int(digits) if digits else 1
    return {
        "action": "open",
        "ordinal": ordinal,
        "go_back": bool(m.group("back")),
        "new_tab": bool(m.group("newtab")),
    }


def _is_meaningful_result_label(text: str) -> bool:
    t = " ".join((text or "").strip().split())
    if len(t) < 4:
        return False
    low = t.lower().strip(" .:-•|")
    if low in _CHROME_SKIP_TEXT:
        return False
    if low.startswith(("http://", "https://")) and len(low) < 16:
        return False
    if re.fullmatch(r"[\d\s.,/]+", low):
        return False
    return True


def filter_search_results(raw_elements: list[dict[str, Any]], hwnd: int = 0) -> list[SearchResultLink]:
    """Filter UIA element dicts to ordered, deduplicated content links/results."""
    candidates: list[dict[str, Any]] = []
    seen_titles: set[str] = set()
    for el in raw_elements:
        role = str(el.get("role") or "")
        if role not in {"AXLink", "AXHeading"}:
            continue
        title = " ".join(str(el.get("title") or el.get("label") or "").strip().split())
        if not _is_meaningful_result_label(title):
            continue
        w = int(el.get("w") or 0)
        h = int(el.get("h") or 0)
        y = int(el.get("y") or 0)
        x = int(el.get("x") or 0)
        if w < 24 or h < 12 or y < 80:  # skip browser tab bar & address bar chrome
            continue
        key = title.lower()[:80]
        if key in seen_titles:
            continue
        seen_titles.add(key)
        candidates.append({"title": title[:120], "x": x, "y": y, "w": w, "h": h})

    # Reading order: top-to-bottom, then left-to-right
    candidates.sort(key=lambda c: (round(c["y"] / 20.0), c["x"]))
    return [
        SearchResultLink(
            index=i + 1,
            title=c["title"],
            hwnd=hwnd,
            rect=(c["x"], c["y"], c["w"], c["h"]),
        )
        for i, c in enumerate(candidates[:15])
    ]


def extract_search_results(
    hwnd: int = 0,
    *,
    elements_override: list[dict[str, Any]] | None = None,
    time_budget_s: float = 0.50,
) -> list[SearchResultLink]:
    """Extract ordered visible search-result links from the active browser document."""
    if elements_override is not None:
        return filter_search_results(elements_override, hwnd=hwnd)
    if sys.platform != "win32":
        return []
    candidates = browser_tabs._browser_hwnds(hwnd)
    if not candidates:
        return []
    target_hwnd = candidates[0]
    from .windows_uia import _UIA

    found: list[dict[str, Any]] = []
    deadline = time.monotonic() + max(0.1, time_budget_s)
    try:
        uia = _UIA()
    except Exception:
        return []
    try:
        if not uia._walker.value:
            return []
        root = ctypes.c_void_p()
        if uia._el_from_hwnd(uia._uia, wintypes.HWND(int(target_hwnd)), ctypes.byref(root)) != 0 or not root.value:
            return []
        stack: list[tuple[ctypes.c_void_p, int]] = [(root, 0)]
        visited = 0
        while stack and visited < 900 and len(found) < 80 and time.monotonic() < deadline:
            node, depth = stack.pop()
            visited += 1
            try:
                props = uia.read_props(node)
                if props.get("password") or props.get("offscreen"):
                    continue
                role = str(props.get("role") or "")
                if role in {"AXLink", "AXHeading"}:
                    found.append(props)
                if depth < 20:
                    child = ctypes.c_void_p()
                    if uia._w_first(uia._walker, node, ctypes.byref(child)) == 0 and child.value:
                        cur = child
                        cnt = 0
                        kids: list[ctypes.c_void_p] = []
                        while cur.value and cnt < 120:
                            kids.append(cur)
                            cnt += 1
                            nxt = ctypes.c_void_p()
                            if uia._w_next(uia._walker, cur, ctypes.byref(nxt)) != 0 or not nxt.value:
                                break
                            cur = nxt
                        for k in reversed(kids):
                            stack.append((k, depth + 1))
            finally:
                uia.release(node)
        for rem, _d in stack:
            uia.release(rem)
    except Exception:
        return []
    finally:
        uia.close()
    return filter_search_results(found, hwnd=target_hwnd)


def describe_results(results: list[SearchResultLink], max_show: int = 5) -> str:
    if not results:
        return "No visible search results or links detected."
    lines = [f"{r.index}. {r.title[:65]}" for r in results[:max_show]]
    more = f" (+{len(results) - max_show} more)" if len(results) > max_show else ""
    return f"Visible results{more}: " + "; ".join(lines) + "."


def open_result(
    ordinal: int = 1,
    *,
    new_tab: bool = False,
    go_back: bool = False,
    hwnd: int = 0,
    live: bool = True,
    on_highlight: Callable[[str, dict[str, Any]], None] | None = None,
    elements_override: list[dict[str, Any]] | None = None,
    settle_s: float = 0.55,
) -> dict[str, Any]:
    """Open the Nth visible browser result and verify the page/tab actually changed."""
    if go_back and live:
        browsers = browser_tabs._browser_hwnds(hwnd)
        if browsers:
            windows_layout.focus_window(browsers[0])
        windows_layout.send_key("alt", "left")
        if settle_s > 0:
            time.sleep(settle_s)

    results = extract_search_results(hwnd, elements_override=elements_override)
    if not results:
        return {"ok": False, "verified": False, "status": "not_found", "error": "No visible search results found."}

    idx = len(results) - 1 if ordinal == -1 else ordinal - 1
    if not (0 <= idx < len(results)):
        return {
            "ok": False,
            "verified": False,
            "status": "out_of_range",
            "error": f"Only {len(results)} result(s) visible; cannot open #{ordinal}.",
        }
    target = results[idx]
    cx, cy = target.center
    if on_highlight is not None:
        try:
            on_highlight("box", {"x": target.rect[0], "y": target.rect[1], "w": target.rect[2], "h": target.rect[3], "color": "#2563EB"})
            on_highlight("label", {"x": target.rect[0], "y": max(8, target.rect[1] - 24), "text": f"#{target.index}: {target.title[:24]}", "color": "#2563EB"})
        except Exception:
            pass

    if not live:
        return {"ok": True, "verified": True, "status": "dry_run", "title": target.title, "index": target.index, "message": f"Would open result #{target.index}: {target.title}."}

    before_title = windows_layout.window_title(target.hwnd) if target.hwnd else ""
    before_url = browser_tabs.active_tab_url(target.hwnd) if target.hwnd else ""
    if target.hwnd:
        windows_layout.focus_window(target.hwnd)

    if new_tab:
        # Hold Ctrl while gliding & clicking so Chrome/Edge/Firefox opens in a new background/foreground tab.
        windows_layout.glide_cursor(cx, cy)
        from .windows import INPUT, KEYEVENTF_KEYUP, MOUSEEVENTF_LEFTDOWN, MOUSEEVENTF_LEFTUP, _key_input, _mouse_input

        windows_layout._call_send_input([_key_input(0x11, 0, 0)])
        time.sleep(0.03)
        windows_layout._call_send_input([_mouse_input(MOUSEEVENTF_LEFTDOWN)])
        time.sleep(0.04)
        windows_layout._call_send_input([_mouse_input(MOUSEEVENTF_LEFTUP)])
        time.sleep(0.03)
        windows_layout._call_send_input([_key_input(0x11, 0, KEYEVENTF_KEYUP)])
    else:
        windows_layout.glide_click(cx, cy)

    if settle_s > 0:
        time.sleep(settle_s)
    after_title = windows_layout.window_title(target.hwnd) if target.hwnd else ""
    after_url = browser_tabs.active_tab_url(target.hwnd) if target.hwnd else ""
    changed = (after_title != before_title) or (after_url != before_url)
    return {
        "ok": True,
        "verified": bool(changed or not target.hwnd),
        "status": "ok" if (changed or not target.hwnd) else "unverified",
        "title": target.title,
        "index": target.index,
        "message": (
            f"Opened result #{target.index}: {target.title[:60]}."
            if (changed or not target.hwnd)
            else f"Clicked result #{target.index} ({target.title[:50]}), but the page title/URL did not change yet."
        ),
    }
