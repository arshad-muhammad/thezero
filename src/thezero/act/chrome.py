"""Google Chrome window, profile-chooser detection, and verified profile selection."""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

from ..capture.ocr import OcrResult, run_ocr
from ..types import Frame
from .events import OSEvent
from .windows_uia import focus_window, foreground_elements, invoke_uia_element, list_top_windows

_ORDINALS: dict[str, int] = {
    "first": 1,
    "1st": 1,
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
    "sixth": 6,
    "6th": 6,
    "last": -1,
}

_PICKER_TITLE_FRAGMENTS = (
    "who's using chrome",
    "who is using chrome",
    "choose a profile",
    "select a profile",
    "profile picker",
)

_PICKER_NON_CARD_LABELS = frozenset(
    {
        "add",
        "add profile",
        "guest",
        "guest mode",
        "browse as guest",
        "show on startup",
        "show profile picker at startup",
        "minimize",
        "maximize",
        "restore",
        "close",
        "more actions",
        "edit",
        "delete",
        "who's using chrome?",
        "who is using chrome?",
        "with chrome profiles you can separate all your chrome stuff. create profiles for friends and family, or split between work and fun.",
    }
)


@dataclass(frozen=True)
class ChromeProfileCard:
    index: int  # 1-based visual reading order
    name: str
    x: int
    y: int
    w: int
    h: int
    source: str  # "uia" | "ocr"
    role: str = ""
    auto_id: str = ""

    @property
    def center(self) -> tuple[int, int]:
        return int(round(self.x + self.w / 2.0)), int(round(self.y + self.h / 2.0))


@dataclass
class ChromeActionResult:
    ok: bool
    verified: bool
    status: str  # browser_active | reused_window | profile_chooser | profile_selected | needs_user | failed
    hwnd: int = 0
    title: str = ""
    selected_profile: str = ""
    visible_profiles: tuple[str, ...] = ()
    method: str = ""
    reason: str = ""
    retries: int = 0


def read_chrome_profiles(user_data_dir: Path | None = None) -> list[dict[str, str]]:
    """Safely inspect Chrome `Local State` profile metadata if accessible (read-only)."""
    base = user_data_dir
    if base is None:
        local_app = os.environ.get("LOCALAPPDATA", "")
        if local_app:
            base = Path(local_app) / "Google" / "Chrome" / "User Data"
    if base is None:
        return []
    state_file = base / "Local State"
    try:
        if not state_file.is_file():
            return []
        raw = json.loads(state_file.read_text(encoding="utf-8", errors="replace"))
        cache = (raw.get("profile") or {}).get("info_cache") or {}
        out: list[dict[str, str]] = []
        for dir_name, info in cache.items():
            if not isinstance(info, dict):
                continue
            name = str(info.get("name") or dir_name).strip()
            gaia = str(info.get("gaia_name") or "").strip()
            out.append({"dir": str(dir_name), "name": name, "gaia_name": gaia})
        return out
    except Exception:
        return []


def is_profile_picker_title(title: str) -> bool:
    low = (title or "").strip().lower()
    return any(frag in low for frag in _PICKER_TITLE_FRAGMENTS)


def find_chrome_windows(
    list_windows_fn: Callable[[], list[dict[str, Any]]] | None = None,
) -> list[dict[str, Any]]:
    """Return open Chrome windows sorted foreground-first."""
    wins = (list_windows_fn or list_top_windows)()
    out = [
        w
        for w in wins
        if str(w.get("exe") or "").lower() == "chrome.exe"
        or ("chrome" in str(w.get("title") or "").lower() and str(w.get("class") or "").startswith("Chrome_"))
        or is_profile_picker_title(str(w.get("title") or ""))
    ]
    out.sort(key=lambda w: (0 if w.get("foreground") else 1, 1 if w.get("minimized") else 0))
    return out


def _is_non_card_label(label: str) -> bool:
    low = " ".join((label or "").strip().lower().split())
    if not low or len(low) > 64:
        return True
    if low in _PICKER_NON_CARD_LABELS:
        return True
    if low.startswith(("who's using chrome", "who is using chrome", "with chrome profiles", "show on startup")):
        return True
    return False


def extract_profile_cards_from_uia(
    elements: list[dict[str, Any]],
    known_names: tuple[str, ...] = (),
) -> list[ChromeProfileCard]:
    """Identify clickable Chrome profile cards in visual reading order from UIA elements."""
    candidates: list[dict[str, Any]] = []
    known_low = {k.lower() for k in known_names if k}
    for el in elements:
        role = str(el.get("role") or "")
        title = str(el.get("title") or "").strip()
        w = float(el.get("w", 0.0))
        h = float(el.get("h", 0.0))
        if w < 18 or h < 18 or not title or _is_non_card_label(title):
            continue
        if role not in {"AXButton", "AXListItem", "AXLink", "AXGroup", "AXOutlineRow"}:
            continue
        # Profile cards are typically larger tiles or match known profile names.
        if title.lower() in known_low or (w >= 64 and h >= 56) or role == "AXButton":
            candidates.append(el)

    candidates.sort(key=lambda el: (round(float(el.get("y", 0.0)) / 48.0), float(el.get("x", 0.0))))
    # Deduplicate overlapping child/parent labels at nearly identical positions
    deduped: list[ChromeProfileCard] = []
    for el in candidates:
        title = str(el.get("title") or "").strip()
        cx = int(round(float(el["x"]) + float(el["w"]) / 2.0))
        cy = int(round(float(el["y"]) + float(el["h"]) / 2.0))
        if any(abs(c.center[0] - cx) < 28 and abs(c.center[1] - cy) < 28 for c in deduped):
            continue
        deduped.append(
            ChromeProfileCard(
                index=len(deduped) + 1,
                name=title,
                x=int(round(float(el["x"]))),
                y=int(round(float(el["y"]))),
                w=int(round(float(el["w"]))),
                h=int(round(float(el["h"]))),
                source="uia",
                role=str(el.get("role") or ""),
                auto_id=str(el.get("id") or ""),
            )
        )
    return deduped


def extract_profile_cards_from_ocr(
    ocr: OcrResult,
    known_names: tuple[str, ...] = (),
) -> list[ChromeProfileCard]:
    """Identify profile card labels visually from OCR chips when Chrome UIA is incomplete."""
    chips = ocr.chips(gap_factor=1.6)
    known_low = {k.lower() for k in known_names if k}
    filtered = []
    for ch in chips:
        txt = ch.text.strip()
        if not txt or _is_non_card_label(txt):
            continue
        # Header titles sit near top; footer buttons ("Add", "Guest") were filtered above.
        if txt.lower() in known_low or (len(txt) <= 32 and ch.w >= 12 and ch.h >= 8):
            filtered.append(ch)
    filtered.sort(key=lambda c: (round(c.y / 36.0), c.x))
    return [
        ChromeProfileCard(
            index=idx,
            name=c.text.strip(),
            x=int(round(c.x)),
            y=int(round(c.y)),
            w=int(round(c.w)),
            h=int(round(c.h)),
            source="ocr",
        )
        for idx, c in enumerate(filtered, 1)
    ]


def match_profile_card(query: str, cards: list[ChromeProfileCard]) -> ChromeProfileCard | None:
    """Match ordinal (`third profile`, `3rd`) or name (`Work`, `Profile 2`) against visible cards."""
    if not cards:
        return None
    q = (query or "").strip()
    if not q:
        return cards[0] if len(cards) == 1 else None
    low = q.lower()
    toks = re.findall(r"[a-z0-9]+", low)
    ordinal = next((_ORDINALS[t] for t in toks if t in _ORDINALS), None)
    if ordinal is not None:
        idx = len(cards) - 1 if ordinal == -1 else ordinal - 1
        return cards[idx] if 0 <= idx < len(cards) else None

    for card in cards:
        c_low = card.name.lower()
        if c_low == low or low in c_low or c_low in low:
            return card
    return None


def _click_card(backend, x: int, y: int) -> None:
    backend.post(OSEvent("mouse_down", float(x), float(y), button="left"))
    time.sleep(0.025)
    backend.post(OSEvent("mouse_up", float(x), float(y), button="left"))


def select_chrome_profile(
    query: str,
    *,
    frame: Frame | None = None,
    wait_s: float = 2.5,
    list_windows_fn: Callable[[], list[dict[str, Any]]] | None = None,
    focus_fn: Callable[[int], bool] | None = None,
    uia_fn: Callable[..., list[dict[str, Any]]] | None = None,
    ocr_fn: Callable[..., OcrResult] | None = None,
    invoke_fn: Callable[..., dict[str, Any] | None] | None = None,
    backend_factory: Callable[[], Any] | None = None,
) -> ChromeActionResult:
    """Inspect Chrome profile chooser via UIA + OCR, click matching profile, and verify transition."""
    focus = focus_fn or focus_window
    get_uia = uia_fn or foreground_elements
    get_ocr = ocr_fn or run_ocr
    invoke = invoke_fn or invoke_uia_element

    wins = find_chrome_windows(list_windows_fn)
    picker = next((w for w in wins if is_profile_picker_title(str(w.get("title") or ""))), None)
    if picker is None and not wins:
        return ChromeActionResult(ok=False, verified=False, status="failed", reason="No Chrome window found")
    if picker is None and wins:
        w0 = wins[0]
        focus(int(w0["hwnd"]))
        return ChromeActionResult(
            ok=True,
            verified=True,
            status="reused_window",
            hwnd=int(w0["hwnd"]),
            title=str(w0.get("title") or ""),
            method="focus_existing",
            reason="Chrome browser session already active",
        )

    assert picker is not None
    picker_hwnd = int(picker["hwnd"])
    focus(picker_hwnd)
    time.sleep(0.08)

    known_meta = read_chrome_profiles()
    known_names = tuple(p["name"] for p in known_meta if p.get("name"))

    rect = picker.get("rect") or (0, 0, 1280, 800)
    sw, sh = 1920, 1080
    if frame is not None:
        sw, sh = frame.width, frame.height
    elif sys.platform == "win32":
        import ctypes

        sw = int(ctypes.WinDLL("user32").GetSystemMetrics(0) or 1920)
        sh = int(ctypes.WinDLL("user32").GetSystemMetrics(1) or 1080)

    uia_els = get_uia(frame_width=sw, frame_height=sh, hwnd=picker_hwnd, max_elements=150, max_nodes=900)
    cards = extract_profile_cards_from_uia(uia_els, known_names)

    if not cards and frame is not None:
        bbox = (int(rect[0]), int(rect[1]), max(100, int(rect[2])), max(100, int(rect[3]))) if len(rect) == 4 else None
        ocr_res = get_ocr(frame, bbox=bbox)
        cards = extract_profile_cards_from_ocr(ocr_res, known_names)

    names_tuple = tuple(c.name for c in cards)
    if not cards:
        return ChromeActionResult(
            ok=False,
            verified=False,
            status="needs_user",
            hwnd=picker_hwnd,
            title=str(picker.get("title") or ""),
            reason="Chrome profile chooser is open, but no profile cards could be identified confidently",
        )

    target_card = match_profile_card(query, cards)
    if target_card is None:
        return ChromeActionResult(
            ok=False,
            verified=False,
            status="needs_user",
            hwnd=picker_hwnd,
            title=str(picker.get("title") or ""),
            visible_profiles=names_tuple,
            reason=f"Multiple Chrome profiles visible ({', '.join(names_tuple)}); clarify which profile to open",
        )

    # Attempt 1: UIA pattern invocation by card label, else direct center click on verified card coordinates.
    retries = 0
    method = f"{target_card.source}_invoke"
    hit = invoke(picker_hwnd, title=target_card.name, roles={"AXButton", "AXListItem", "AXLink", "AXGroup"})
    clicked = False
    if hit is None or not hit.get("invoked"):
        backend = backend_factory() if backend_factory is not None else _default_backend()
        cx, cy = target_card.center
        _click_card(backend, cx, cy)
        method = f"{target_card.source}_click"
        clicked = True

    # Never assume click dismissed picker — poll until chooser disappears / real Chrome browser appears.
    for attempt in range(2):
        deadline = time.monotonic() + (wait_s if attempt == 0 else min(1.5, wait_s))
        while time.monotonic() < deadline:
            cur_wins = find_chrome_windows(list_windows_fn)
            non_picker = [w for w in cur_wins if not is_profile_picker_title(str(w.get("title") or ""))]
            if non_picker:
                chosen = non_picker[0]
                return ChromeActionResult(
                    ok=True,
                    verified=True,
                    status="profile_selected",
                    hwnd=int(chosen["hwnd"]),
                    title=str(chosen.get("title") or ""),
                    selected_profile=target_card.name,
                    visible_profiles=names_tuple,
                    method=method,
                    reason=f"Opened Chrome profile '{target_card.name}' ({chosen.get('title')})",
                    retries=retries,
                )
            time.sleep(0.08)

        # Retry once cleanly if picker stayed open (first click may have only activated window or missed pattern).
        if attempt == 0 and not clicked:
            retries += 1
            focus(picker_hwnd)
            backend = backend_factory() if backend_factory is not None else _default_backend()
            cx, cy = target_card.center
            _click_card(backend, cx, cy)
            method = f"{target_card.source}_retry_click"
        else:
            break

    return ChromeActionResult(
        ok=False,
        verified=False,
        status="profile_chooser",
        hwnd=picker_hwnd,
        title=str(picker.get("title") or ""),
        selected_profile=target_card.name,
        visible_profiles=names_tuple,
        method=method,
        reason=f"Chrome stayed on profile chooser after selecting '{target_card.name}'",
        retries=retries,
    )


def _default_backend():
    if sys.platform == "win32":
        from .windows import WindowsBackend

        return WindowsBackend()
    from .quartz import DryRunBackend

    return DryRunBackend()


def open_chrome_smart(
    profile_query: str = "",
    *,
    frame: Frame | None = None,
    wait_s: float = 2.5,
    list_windows_fn: Callable[[], list[dict[str, Any]]] | None = None,
    focus_fn: Callable[[int], bool] | None = None,
    popen_fn: Callable[..., Any] | None = None,
    which_fn: Callable[[str], str | None] | None = None,
    **select_kwargs,
) -> ChromeActionResult:
    """Open Chrome or reuse an existing Chrome session cleanly, handling the profile chooser when present."""
    focus = focus_fn or focus_window
    wins = find_chrome_windows(list_windows_fn)
    picker = next((w for w in wins if is_profile_picker_title(str(w.get("title") or ""))), None)
    active_browsers = [w for w in wins if not is_profile_picker_title(str(w.get("title") or ""))]

    if picker is not None:
        return select_chrome_profile(
            profile_query,
            frame=frame,
            wait_s=wait_s,
            list_windows_fn=list_windows_fn,
            focus_fn=focus,
            **select_kwargs,
        )

    if active_browsers and not profile_query:
        w0 = active_browsers[0]
        focus(int(w0["hwnd"]))
        return ChromeActionResult(
            ok=True,
            verified=True,
            status="reused_window",
            hwnd=int(w0["hwnd"]),
            title=str(w0.get("title") or ""),
            method="focus_existing",
            reason=f"Focused existing Chrome window ({w0.get('title')})",
        )

    exe = (which_fn or shutil.which)("chrome.exe")
    if not exe and sys.platform == "win32":
        from .windows import _app_paths_exe

        exe = _app_paths_exe("chrome.exe")
    if not exe:
        return ChromeActionResult(ok=False, verified=False, status="failed", reason="chrome.exe not found")

    (popen_fn or subprocess.Popen)([exe], close_fds=True)
    deadline = time.monotonic() + max(2.0, wait_s)
    while time.monotonic() < deadline:
        cur = find_chrome_windows(list_windows_fn)
        new_picker = next((w for w in cur if is_profile_picker_title(str(w.get("title") or ""))), None)
        if new_picker is not None:
            if profile_query:
                return select_chrome_profile(
                    profile_query,
                    frame=frame,
                    wait_s=wait_s,
                    list_windows_fn=list_windows_fn,
                    focus_fn=focus,
                    **select_kwargs,
                )
            return ChromeActionResult(
                ok=True,
                verified=True,
                status="profile_chooser",
                hwnd=int(new_picker["hwnd"]),
                title=str(new_picker.get("title") or ""),
                method="launch_picker",
                reason="Chrome opened profile chooser",
            )
        browsers = [w for w in cur if not is_profile_picker_title(str(w.get("title") or ""))]
        if browsers:
            w0 = browsers[0]
            return ChromeActionResult(
                ok=True,
                verified=True,
                status="browser_active",
                hwnd=int(w0["hwnd"]),
                title=str(w0.get("title") or ""),
                method="launch_browser",
                reason=f"Chrome opened ({w0.get('title')})",
            )
        time.sleep(0.08)

    return ChromeActionResult(ok=False, verified=False, status="failed", reason="Chrome window did not appear in time")
