"""DPI-aware Windows window layout, tiling, swapping, navigation, focus, and input helpers.

Adapted from Line's production Windows action layer for TheZero:
- Uses `SetThreadDpiAwarenessContext(PER_MONITOR_V2)` so coordinates are real physical pixels.
- Compensates Windows 11's invisible DWM resize border (`DWMWA_EXTENDED_FRAME_BOUNDS`) so tiled
  windows sit edge-to-edge without gaps.
- Reads the default HTTPS browser from the registry and Chromium's `Local State` `last_used`
  profile so `--new-window` opens signed in without triggering the profile picker.
- Supports swapping quarters (`move_to`), reusing open site windows (`existing_window` +
  `navigate` with title-change focus hold), compact main-screen placement (`onto_main_screen`),
  reliable focus (`Alt` tap + `AttachThreadInput` fallback), smoothstep cursor glide, and safe
  clipboard text paste (save/restore).
"""

from __future__ import annotations

import ctypes
import json
import math
import os
import re
import shutil
import subprocess
import sys
import time
from ctypes import wintypes
from urllib.parse import parse_qs, unquote_plus, urlsplit

from .._win32 import OUR_TAG

BROWSERS: dict[str, tuple[str, list[str]]] = {
    "ChromeHTML": (
        "chrome.exe",
        [
            r"%ProgramFiles%\Google\Chrome\Application\chrome.exe",
            r"%ProgramFiles(x86)%\Google\Chrome\Application\chrome.exe",
            r"%LocalAppData%\Google\Chrome\Application\chrome.exe",
        ],
    ),
    "BraveHTML": (
        "brave.exe",
        [
            r"%ProgramFiles%\BraveSoftware\Brave-Browser\Application\brave.exe",
            r"%LocalAppData%\BraveSoftware\Brave-Browser\Application\brave.exe",
        ],
    ),
    "MSEdgeHTM": (
        "msedge.exe",
        [
            r"%ProgramFiles(x86)%\Microsoft\Edge\Application\msedge.exe",
            r"%ProgramFiles%\Microsoft\Edge\Application\msedge.exe",
        ],
    ),
    "FirefoxURL": (
        "firefox.exe",
        [r"%ProgramFiles%\Mozilla Firefox\firefox.exe"],
    ),
}

BROWSER_NAMES: dict[str, str] = {
    "chrome": "ChromeHTML",
    "google chrome": "ChromeHTML",
    "brave": "BraveHTML",
    "edge": "MSEdgeHTM",
    "microsoft edge": "MSEdgeHTM",
    "firefox": "FirefoxURL",
}

USER_DATA: dict[str, str] = {
    "chrome.exe": r"%LocalAppData%\Google\Chrome\User Data",
    "brave.exe": r"%LocalAppData%\BraveSoftware\Brave-Browser\User Data",
    "msedge.exe": r"%LocalAppData%\Microsoft\Edge\User Data",
}

_BROWSER_TITLES = (
    " - brave",
    " - google chrome",
    " - microsoft edge",
    " - mozilla firefox",
    " - opera",
    " - vivaldi",
    " - arc",
)

SITE_NAMES: dict[str, str] = {
    "youtube.com": "youtube",
    "youtu.be": "youtube",
    "github.com": "github",
    "maps.google.com": "google maps",
    "mail.google.com": "gmail",
    "web.whatsapp.com": "whatsapp",
    "chatgpt.com": "chatgpt",
    "x.com": " / x",
    "linkedin.com": "linkedin",
    "instagram.com": "instagram",
    "amazon.in": "amazon",
    "amazon.com": "amazon",
    "flipkart.com": "flipkart",
    "open.spotify.com": "spotify",
    "calendar.google.com": "google calendar",
    "claude.ai": "claude",
    "reddit.com": "reddit",
    "docs.google.com": "google docs",
    "drive.google.com": "google drive",
}

TITLE_HINTS: dict[str, str] = {
    "premiere": "premiere",
    "premiere pro": "premiere",
    "vs code": "visual studio code",
    "vscode": "visual studio code",
    "code": "visual studio code",
    "browser": " - ",
    "explorer": "file explorer",
    "files": "file explorer",
    "maps": "maps",
    "google maps": "maps",
    "calc": "calculator",
    "calculator": "calculator",
}

SKIP_TITLES = frozenset(
    {
        "thezero",
        "thezero overlay",
        "program manager",
        "windows input experience",
        "task switching",
        "start",
        "search",
        "notification center",
        "action center",
        "system tray overflow window.",
    }
)

REGIONS: dict[str, tuple[int, int, int, int]] = {
    "top left": (0, 0, 2, 2),
    "top right": (1, 0, 2, 2),
    "bottom left": (0, 1, 2, 2),
    "bottom right": (1, 1, 2, 2),
    "left": (0, 0, 2, 1),
    "right": (1, 0, 2, 1),
    "top": (0, 0, 1, 2),
    "bottom": (0, 1, 1, 2),
    "full": (0, 0, 1, 1),
}

SW_MINIMIZE = 6
SW_MAXIMIZE = 3
SW_RESTORE = 9
WM_CLOSE = 0x0010
SWP_NOZORDER = 0x0004
SWP_SHOWWINDOW = 0x0040
DWMWA_EXTENDED_FRAME_BOUNDS = 9
DWMWA_CLOAKED = 14
GW_OWNER = 4
GWL_EXSTYLE = -20
WS_EX_TOOLWINDOW = 0x80
SPI_GETWORKAREA = 0x0030
PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
INPUT_KEYBOARD = 1
KEYEVENTF_KEYUP = 0x0002
KEYEVENTF_UNICODE = 0x0004
CF_UNICODETEXT = 13
GMEM_MOVEABLE = 0x0002

VK_MAP = {
    "enter": 0x0D,
    "return": 0x0D,
    "esc": 0x1B,
    "escape": 0x1B,
    "ctrl": 0x11,
    "alt": 0x12,
    "shift": 0x10,
    "win": 0x5B,
    "tab": 0x09,
    "space": 0x20,
    "back": 0x08,
    "home": 0x24,
    "end": 0x23,
    "pgup": 0x21,
    "pgdn": 0x22,
    "left": 0x25,
    "up": 0x26,
    "right": 0x27,
    "down": 0x28,
    "f5": 0x74,
    "f11": 0x7A,
    "a": 0x41,
    "c": 0x43,
    "d": 0x44,
    "f": 0x46,
    "g": 0x47,
    "h": 0x48,
    "j": 0x4A,
    "k": 0x4B,
    "l": 0x4C,
    "m": 0x4D,
    "n": 0x4E,
    "p": 0x50,
    "r": 0x52,
    "s": 0x53,
    "t": 0x54,
    "v": 0x56,
    "w": 0x57,
    "x": 0x58,
    "y": 0x59,
    "z": 0x5A,
    "plus": 0xBB,
    "minus": 0xBD,
    "zero": 0x30,
    "period": 0xBE,
    "volume_mute": 0xAD,
    "volume_down": 0xAE,
    "volume_up": 0xAF,
    "media_next": 0xB0,
    "media_prev": 0xB1,
    "media_stop": 0xB2,
    "media_play_pause": 0xB3,
}

LAST_TILED: list[int] = []
LAST_BROWSER_HWND: int = 0
LAST_NEW_TAB_AT: float = 0.0
NEW_TAB_WINDOW_S: float = 180.0

_NEW_TAB_TITLES = (
    "new tab",
    "start page",
    "about:blank",
    "speed dial",
    "untitled",
    "mozilla firefox",
)

if sys.platform == "win32":
    _user32 = ctypes.WinDLL("user32", use_last_error=True)
    _dwm = ctypes.WinDLL("dwmapi", use_last_error=True)
    _kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    try:
        _user32.SetThreadDpiAwarenessContext.restype = ctypes.c_void_p
        _user32.SetThreadDpiAwarenessContext.argtypes = [ctypes.c_void_p]
    except Exception:
        pass
    try:
        _kernel32.GlobalAlloc.restype = ctypes.c_void_p
        _kernel32.GlobalAlloc.argtypes = [wintypes.UINT, ctypes.c_size_t]
        _kernel32.GlobalLock.restype = ctypes.c_void_p
        _kernel32.GlobalLock.argtypes = [ctypes.c_void_p]
        _kernel32.GlobalUnlock.argtypes = [ctypes.c_void_p]
        _kernel32.GlobalFree.argtypes = [ctypes.c_void_p]
        _user32.GetClipboardData.restype = ctypes.c_void_p
        _user32.GetClipboardData.argtypes = [wintypes.UINT]
        _user32.SetClipboardData.restype = ctypes.c_void_p
        _user32.SetClipboardData.argtypes = [wintypes.UINT, ctypes.c_void_p]
    except Exception:
        pass
    _ENUM_PROC = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

    class _KEYBDINPUT(ctypes.Structure):
        _fields_ = [
            ("wVk", wintypes.WORD),
            ("wScan", wintypes.WORD),
            ("dwFlags", wintypes.DWORD),
            ("time", wintypes.DWORD),
            ("dwExtraInfo", ctypes.c_size_t),
        ]

    class _INPUT_UNION(ctypes.Union):
        _fields_ = [("ki", _KEYBDINPUT), ("pad", ctypes.c_byte * 32)]

    class _INPUT(ctypes.Structure):
        _fields_ = [("type", wintypes.DWORD), ("u", _INPUT_UNION)]
else:
    _user32 = None
    _dwm = None
    _kernel32 = None
    _ENUM_PROC = None


class PhysicalPixels:
    """Context manager enabling PER_MONITOR_V2 DPI awareness for exact pixel math."""

    def __init__(self) -> None:
        self._old = None

    def __enter__(self):
        if _user32 is not None:
            try:
                self._old = _user32.SetThreadDpiAwarenessContext(ctypes.c_void_p(-4))
            except Exception:
                self._old = None
        return self

    def __exit__(self, *exc) -> None:
        if _user32 is not None and self._old:
            try:
                _user32.SetThreadDpiAwarenessContext(ctypes.c_void_p(self._old))
            except Exception:
                pass


def available() -> bool:
    return sys.platform == "win32"


def grid(n: int) -> tuple[int, int]:
    """Return `(cols, rows)`: 1->1x1, 2->2x1, 3-4->2x2, 5-6->3x2, 7-9->3x3."""
    if n <= 2:
        return max(n, 1), 1
    if n <= 4:
        return 2, 2
    cols = math.ceil(math.sqrt(n))
    return cols, math.ceil(n / cols)


def region_of(text: str) -> str:
    """Parse natural placement phrases into canonical region keys."""
    t = (text or "").lower()
    m = re.search(
        r"\b(top|upper|bottom|lower)[\s-]+(left|right)\b|\b(left|right)[\s-]+(top|upper|bottom|lower)\b",
        t,
    )
    if m:
        v = m.group(1) or m.group(4) or ""
        h = m.group(2) or m.group(3) or ""
        return f"{'top' if v in ('top', 'upper') else 'bottom'} {h}"
    if re.search(r"\b(?:full ?screen|maximi[sz]e|whole screen|entire screen|full)\b", t):
        return "full"
    for word, region in (
        ("left", "left"),
        ("right", "right"),
        ("top", "top"),
        ("upper", "top"),
        ("bottom", "bottom"),
        ("lower", "bottom"),
    ):
        if re.search(rf"\b{word}\b", t):
            return region
    return ""


def last_profile(exe: str) -> str | None:
    """Return the last-used Chromium profile so new windows open signed in."""
    base = USER_DATA.get(exe.lower())
    if not base:
        return None
    try:
        path = os.path.join(os.path.expandvars(base), "Local State")
        with open(path, encoding="utf-8") as fh:
            state = json.load(fh)
        return state.get("profile", {}).get("last_used") or "Default"
    except Exception:
        return None


def _default_progid() -> str:
    if sys.platform != "win32":
        return ""
    import winreg

    try:
        with winreg.OpenKey(
            winreg.HKEY_CURRENT_USER,
            r"Software\Microsoft\Windows\Shell\Associations\UrlAssociations\https\UserChoice",
        ) as key:
            return str(winreg.QueryValueEx(key, "ProgId")[0])
    except OSError:
        return "MSEdgeHTM"


def browser_exe(name: str = "") -> str | None:
    """Return the full executable path for `name` or the user's default HTTPS browser."""
    if sys.platform != "win32":
        return None
    progid = BROWSER_NAMES.get(name.strip().lower(), "") if name else _default_progid()
    for prefix, (exe, paths) in BROWSERS.items():
        if progid.startswith(prefix):
            for p in paths:
                full = os.path.expandvars(p)
                if os.path.isfile(full):
                    return full
            return shutil.which(exe)
    # Fallback to any installed Chromium/Firefox browser if ProgId is custom
    for exe, paths in BROWSERS.values():
        for p in paths:
            full = os.path.expandvars(p)
            if os.path.isfile(full):
                return full
        found = shutil.which(exe)
        if found:
            return found
    return None


def _send_keys_events(events: list[tuple[int, int, int]]) -> None:
    if _user32 is None or not events:
        return
    arr = (_INPUT * len(events))()
    for i, (vk, scan, flags) in enumerate(events):
        arr[i].type = INPUT_KEYBOARD
        arr[i].u.ki = _KEYBDINPUT(vk, scan, flags, 0, OUR_TAG)
    _user32.SendInput(len(events), arr, ctypes.sizeof(_INPUT))


def send_key(*names: str) -> None:
    """Press and release a key or chord (tagged with `OUR_TAG` so our hook ignores it)."""
    if _user32 is None:
        return
    codes = [VK_MAP[n.lower()] for n in names if n.lower() in VK_MAP]
    if not codes:
        return
    _send_keys_events([(c, 0, 0) for c in codes] + [(c, 0, KEYEVENTF_KEYUP) for c in reversed(codes)])


def type_text_fast(text: str) -> None:
    """Send text via tagged `KEYEVENTF_UNICODE` events (Enter for newlines)."""
    if _user32 is None or not text:
        return
    events: list[tuple[int, int, int]] = []
    for ch in text.replace("\r\n", "\n"):
        if ch in ("\n", "\r"):
            events += [(VK_MAP["enter"], 0, 0), (VK_MAP["enter"], 0, KEYEVENTF_KEYUP)]
        elif ch == "\t":
            events += [(VK_MAP["tab"], 0, 0), (VK_MAP["tab"], 0, KEYEVENTF_KEYUP)]
        else:
            units = ch.encode("utf-16-le")
            for i in range(0, len(units), 2):
                cu = units[i] | (units[i + 1] << 8)
                events.append((0, cu, KEYEVENTF_UNICODE))
                events.append((0, cu, KEYEVENTF_UNICODE | KEYEVENTF_KEYUP))
    # Send in reasonable batches so SendInput stays responsive
    batch = 64
    for i in range(0, len(events), batch):
        _send_keys_events(events[i : i + batch])


def _get_clipboard_text() -> str | None:
    if _user32 is None or _kernel32 is None:
        return None
    if not _user32.OpenClipboard(None):
        return None
    try:
        handle = _user32.GetClipboardData(CF_UNICODETEXT)
        if not handle:
            return None
        ptr = _kernel32.GlobalLock(handle)
        if not ptr:
            return None
        try:
            return ctypes.wstring_at(ptr)
        finally:
            _kernel32.GlobalUnlock(handle)
    except Exception:
        return None
    finally:
        _user32.CloseClipboard()


def _set_clipboard_text(text: str) -> bool:
    if _user32 is None or _kernel32 is None:
        return False
    data = (text + "\0").encode("utf-16-le")
    for _ in range(5):
        if _user32.OpenClipboard(None):
            break
        time.sleep(0.02)
    else:
        return False
    try:
        _user32.EmptyClipboard()
        hmem = _kernel32.GlobalAlloc(GMEM_MOVEABLE, len(data))
        if not hmem:
            return False
        ptr = _kernel32.GlobalLock(hmem)
        if not ptr:
            _kernel32.GlobalFree(hmem)
            return False
        try:
            ctypes.memmove(ptr, data, len(data))
        finally:
            _kernel32.GlobalUnlock(hmem)
        if not _user32.SetClipboardData(CF_UNICODETEXT, hmem):
            _kernel32.GlobalFree(hmem)
            return False
        return True
    except Exception:
        return False
    finally:
        _user32.CloseClipboard()


def get_clipboard() -> str | None:
    """Public helper returning current Unicode clipboard text, or None."""
    return _get_clipboard_text()


def set_clipboard(text: str) -> bool:
    """Public helper replacing clipboard contents with `text`."""
    return _set_clipboard_text(text)


def paste_text(text: str, *, restore: bool = True) -> bool:
    """Fast clipboard paste (`Ctrl+V`) saving and restoring the previous clipboard text."""
    if _user32 is None:
        return False
    prev = _get_clipboard_text() if restore else None
    if not _set_clipboard_text(text):
        return False
    send_key("ctrl", "v")
    if restore:
        time.sleep(0.08)
        if prev is not None:
            _set_clipboard_text(prev)
    return True


def window_title(hwnd: int) -> str:
    if _user32 is None or not hwnd:
        return ""
    n = int(_user32.GetWindowTextLengthW(hwnd))
    if n <= 0:
        return ""
    buf = ctypes.create_unicode_buffer(n + 1)
    _user32.GetWindowTextW(hwnd, buf, n + 1)
    return buf.value


def is_tool_window(hwnd: int) -> bool:
    if _user32 is None or not hwnd:
        return True
    ex = int(_user32.GetWindowLongW(hwnd, GWL_EXSTYLE))
    if ex & WS_EX_TOOLWINDOW:
        return True
    if _dwm is not None:
        cloaked = ctypes.c_int(0)
        _dwm.DwmGetWindowAttribute(hwnd, DWMWA_CLOAKED, ctypes.byref(cloaked), ctypes.sizeof(cloaked))
        if cloaked.value:
            return True
    return False


def _exe_of(hwnd: int) -> str:
    if _user32 is None or _kernel32 is None:
        return ""
    pid = wintypes.DWORD(0)
    _user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    h = _kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid.value)
    if not h:
        return ""
    try:
        buf = ctypes.create_unicode_buffer(1024)
        size = wintypes.DWORD(1024)
        if _kernel32.QueryFullProcessImageNameW(h, 0, buf, ctypes.byref(size)):
            return os.path.basename(buf.value).lower()
        return ""
    finally:
        _kernel32.CloseHandle(h)


def windows_of(exe: str) -> list[int]:
    """Visible, titled, unowned top-level windows for `exe` (front-most first)."""
    if _user32 is None or _ENUM_PROC is None:
        return []
    target = exe.lower()
    found: list[int] = []

    def cb(hwnd, _lp):
        if (
            _user32.IsWindowVisible(hwnd)
            and _user32.GetWindowTextLengthW(hwnd) > 0
            and not _user32.GetWindow(hwnd, GW_OWNER)
            and _exe_of(int(hwnd)) == target
        ):
            found.append(int(hwnd))
        return True

    _user32.EnumWindows(_ENUM_PROC(cb), 0)
    return found


def all_user_windows() -> list[tuple[int, str]]:
    """Return `[(hwnd, title), ...]` of visible top-level windows INCLUDING minimized ones."""
    if _user32 is None or _ENUM_PROC is None:
        return []
    out: list[tuple[int, str]] = []

    def cb(hwnd, _lp):
        if _user32.IsWindowVisible(hwnd):
            n = int(_user32.GetWindowTextLengthW(hwnd))
            if n > 0:
                buf = ctypes.create_unicode_buffer(n + 1)
                _user32.GetWindowTextW(hwnd, buf, n + 1)
                title = buf.value
                if title.strip().lower() not in SKIP_TITLES and not is_tool_window(int(hwnd)):
                    out.append((int(hwnd), title))
        return True

    _user32.EnumWindows(_ENUM_PROC(cb), 0)
    return out


def find_any_window(name: str) -> tuple[int, str]:
    """Find a running window by title or app hint, including minimized windows."""
    key = TITLE_HINTS.get((name or "").strip().lower(), (name or "").strip().lower())
    if not key:
        return 0, ""
    for hwnd, title in all_user_windows():
        if key in title.lower():
            return hwnd, title
    # Fallback: match executable basename if available
    for hwnd, title in all_user_windows():
        if key in (exe_of(hwnd) or "").lower():
            return hwnd, title
    return 0, ""


def minimize_window(hwnd: int) -> bool:
    if _user32 is None or not hwnd or not _is_valid_window(hwnd):
        return False
    return bool(_user32.ShowWindow(int(hwnd), SW_MINIMIZE) or True)


def maximize_window(hwnd: int) -> bool:
    if _user32 is None or not hwnd or not _is_valid_window(hwnd):
        return False
    _user32.ShowWindow(int(hwnd), SW_MAXIMIZE)
    focus_window(int(hwnd))
    return True


def restore_window(hwnd: int) -> bool:
    if _user32 is None or not hwnd or not _is_valid_window(hwnd):
        return False
    _user32.ShowWindow(int(hwnd), SW_RESTORE)
    focus_window(int(hwnd))
    return True


def close_window(hwnd: int) -> bool:
    if _user32 is None or not hwnd or not _is_valid_window(hwnd):
        return False
    return bool(_user32.PostMessageW(int(hwnd), WM_CLOSE, 0, 0))


def minimize_all_windows() -> int:
    """Minimize all visible user windows (excluding TheZero overlay & shell)."""
    if _user32 is None:
        return 0
    wins = [(h, t) for h, t in visible_windows() if t.strip().lower() not in SKIP_TITLES and not is_tool_window(h)]
    count = 0
    for h, _t in wins:
        if "thezero" in _t.lower():
            continue
        _user32.ShowWindow(int(h), SW_MINIMIZE)
        count += 1
    if count == 0:
        send_key("win", "d")
    return count


def restore_all_windows() -> int:
    """Restore minimized user windows (excluding TheZero overlay & shell)."""
    if _user32 is None:
        return 0
    count = 0
    for h, t in all_user_windows():
        if _user32.IsIconic(h) and "thezero" not in t.lower():
            _user32.ShowWindow(int(h), SW_RESTORE)
            count += 1
    return count


def toggle_always_on_top(hwnd: int) -> bool:
    """Toggle `WS_EX_TOPMOST` on `hwnd`."""
    if _user32 is None or not hwnd or not _is_valid_window(hwnd):
        return False
    ex = int(_user32.GetWindowLongW(int(hwnd), GWL_EXSTYLE))
    is_top = bool(ex & 0x00000008)  # WS_EX_TOPMOST
    insert_after = ctypes.c_void_p(-2 if is_top else -1)  # HWND_NOTOPMOST / HWND_TOPMOST
    return bool(_user32.SetWindowPos(int(hwnd), insert_after, 0, 0, 0, 0, 0x0001 | 0x0002))  # SWP_NOSIZE|SWP_NOMOVE


def center_window(hwnd: int) -> bool:
    """Center `hwnd` inside the primary monitor's work area."""
    if _user32 is None or not hwnd or not _is_valid_window(hwnd):
        return False
    rect = get_window_rect(hwnd)
    if rect is None:
        return False
    w, h = rect[2] - rect[0], rect[3] - rect[1]
    wa = (ctypes.c_long * 4)()
    if not _user32.SystemParametersInfoW(SPI_GETWORKAREA, 0, ctypes.byref(wa), 0):
        return False
    wl, wt, wr, wb = int(wa[0]), int(wa[1]), int(wa[2]), int(wa[3])
    nx = wl + max(0, (wr - wl - w) // 2)
    ny = wt + max(0, (wb - wt - h) // 2)
    with PhysicalPixels():
        return bool(_user32.MoveWindow(int(hwnd), nx, ny, w, h, True))


def resize_window(hwnd: int, scale_w: float, scale_h: float) -> bool:
    """Resize `hwnd` proportionally while keeping it centered on its current center."""
    if _user32 is None or not hwnd or not _is_valid_window(hwnd):
        return False
    rect = get_window_rect(hwnd)
    if rect is None:
        return False
    l, t, r, b = rect
    w, h = max(240, int((r - l) * scale_w)), max(180, int((b - t) * scale_h))
    cx, cy = (l + r) // 2, (t + b) // 2
    with PhysicalPixels():
        return bool(_user32.MoveWindow(int(hwnd), cx - w // 2, cy - h // 2, w, h, True))


def minimize_except_current() -> int:
    if _user32 is None:
        return 0
    cur_h, _cur_t = target_window()
    n = 0
    for h, t in visible_windows():
        if h == cur_h or t.strip().lower() in SKIP_TITLES or is_tool_window(h) or "thezero" in t.lower():
            continue
        _user32.ShowWindow(int(h), SW_MINIMIZE)
        n += 1
    return n


def maximize_all_windows() -> int:
    if _user32 is None:
        return 0
    n = 0
    for h, t in all_user_windows():
        if "thezero" in t.lower():
            continue
        _user32.ShowWindow(int(h), SW_MAXIMIZE)
        n += 1
    return n


def cascade_windows() -> int:
    if _user32 is None:
        return 0
    wins = [(h, t) for h, t in visible_windows() if t.strip().lower() not in SKIP_TITLES and not is_tool_window(h) and "thezero" not in t.lower()]
    if not wins:
        return 0
    wa = (ctypes.c_long * 4)()
    _user32.SystemParametersInfoW(SPI_GETWORKAREA, 0, ctypes.byref(wa), 0)
    wl, wt, wr, wb = int(wa[0]), int(wa[1]), int(wa[2]), int(wa[3])
    w, h = max(640, int((wr - wl) * 0.65)), max(420, int((wb - wt) * 0.68))
    with PhysicalPixels():
        for i, (hwnd, _t) in enumerate(wins[:10]):
            _user32.ShowWindow(int(hwnd), SW_RESTORE)
            _user32.MoveWindow(int(hwnd), wl + i * 32, wt + i * 32, w, h, True)
    return min(len(wins), 10)


def tile_orientation(orient: str = "horizontal") -> int:
    if _user32 is None:
        return 0
    wins = [(h, t) for h, t in visible_windows() if t.strip().lower() not in SKIP_TITLES and not is_tool_window(h) and "thezero" not in t.lower()][:6]
    if not wins:
        return 0
    wa = (ctypes.c_long * 4)()
    _user32.SystemParametersInfoW(SPI_GETWORKAREA, 0, ctypes.byref(wa), 0)
    wl, wt, wr, wb = int(wa[0]), int(wa[1]), int(wa[2]), int(wa[3])
    n = len(wins)
    with PhysicalPixels():
        for i, (hwnd, _t) in enumerate(wins):
            _user32.ShowWindow(int(hwnd), SW_RESTORE)
            if orient == "vertical":
                cw = (wr - wl) // n
                _user32.MoveWindow(int(hwnd), wl + i * cw, wt, cw, wb - wt, True)
            else:
                ch = (wb - wt) // n
                _user32.MoveWindow(int(hwnd), wl, wt + i * ch, wr - wl, ch, True)
    return n


def close_all_of_app(name: str) -> int:
    if _user32 is None:
        return 0
    key = TITLE_HINTS.get((name or "").strip().lower(), (name or "").strip().lower())
    if not key:
        return 0
    n = 0
    for h, t in all_user_windows():
        if key in t.lower() or key in (exe_of(h) or "").lower():
            if _user32.PostMessageW(int(h), WM_CLOSE, 0, 0):
                n += 1
    return n


def lock_screen() -> bool:
    if _user32 is None:
        return False
    try:
        return bool(_user32.LockWorkStation())
    except Exception:
        return False


def scroll_wheel(notches: int) -> bool:
    """Scroll vertically at the current cursor position (negative = down, positive = up)."""
    if _user32 is None:
        return False
    try:
        from .windows import MOUSEEVENTF_WHEEL, WHEEL_DELTA, _mouse_input

        return _call_send_input([_mouse_input(MOUSEEVENTF_WHEEL, data=int(notches) * WHEEL_DELTA)]) == 1
    except Exception:
        return False


def visible_windows() -> list[tuple[int, str]]:
    """Return `[(hwnd, title), ...]` of visible non-minimized top-level windows (front-most first)."""
    if _user32 is None or _ENUM_PROC is None:
        return []
    out: list[tuple[int, str]] = []

    def cb(hwnd, _lp):
        if _user32.IsWindowVisible(hwnd) and not _user32.IsIconic(hwnd):
            n = int(_user32.GetWindowTextLengthW(hwnd))
            if n > 0:
                buf = ctypes.create_unicode_buffer(n + 1)
                _user32.GetWindowTextW(hwnd, buf, n + 1)
                out.append((int(hwnd), buf.value))
        return True

    _user32.EnumWindows(_ENUM_PROC(cb), 0)
    return out


def target_window() -> tuple[int, str]:
    """Return the front-most real user app window (excluding TheZero overlay & shell chrome)."""
    for hwnd, title in visible_windows():
        if title.strip().lower() in SKIP_TITLES or is_tool_window(hwnd):
            continue
        return hwnd, title
    return 0, ""


def find_by_title(name: str, timeout: float = 0.0, exclude: tuple[int, ...] = ()) -> int:
    """Return front-most visible window whose title contains `name` (waits up to `timeout` s)."""
    if _user32 is None:
        return 0
    key = TITLE_HINTS.get(name.strip().lower(), name.strip().lower())
    if not key:
        return 0
    end = time.monotonic() + max(0.0, timeout)
    while True:
        for hwnd, title in visible_windows():
            t = title.lower()
            if hwnd not in exclude and key in t and t.strip() not in SKIP_TITLES and not is_tool_window(hwnd):
                return hwnd
        if time.monotonic() >= end:
            return 0
        time.sleep(0.08)


def find_window_exact(title_exact: str, timeout: float = 0.0) -> int:
    if _user32 is None:
        return 0
    end = time.monotonic() + max(0.0, timeout)
    while True:
        hwnd = int(_user32.FindWindowW(None, title_exact) or 0)
        if hwnd and _user32.IsWindowVisible(hwnd):
            return hwnd
        if time.monotonic() >= end:
            return 0
        time.sleep(0.08)


def focus_window(hwnd: int) -> bool:
    """Reliably bring `hwnd` to front using Alt-tap + AttachThreadInput fallback."""
    if _user32 is None or _kernel32 is None or not hwnd or not _user32.IsWindow(hwnd):
        return False
    if _user32.IsIconic(hwnd):
        _user32.ShowWindow(hwnd, SW_RESTORE)
    if int(_user32.GetForegroundWindow() or 0) == hwnd:
        return True
    send_key("alt")
    _user32.SetForegroundWindow(hwnd)
    if int(_user32.GetForegroundWindow() or 0) != hwnd:
        fg = int(_user32.GetForegroundWindow() or 0)
        fg_tid = _user32.GetWindowThreadProcessId(fg, None) if fg else 0
        cur_tid = _kernel32.GetCurrentThreadId()
        attached = False
        if fg_tid and fg_tid != cur_tid:
            attached = bool(_user32.AttachThreadInput(cur_tid, fg_tid, True))
        try:
            _user32.BringWindowToTop(hwnd)
            _user32.SetForegroundWindow(hwnd)
        finally:
            if attached:
                _user32.AttachThreadInput(cur_tid, fg_tid, False)
    time.sleep(0.06)
    return int(_user32.GetForegroundWindow() or 0) == hwnd


def bring_front(hwnd: int) -> None:
    focus_window(hwnd)


def _work_area() -> tuple[int, int, int, int]:
    r = wintypes.RECT()
    _user32.SystemParametersInfoW(SPI_GETWORKAREA, 0, ctypes.byref(r), 0)
    return r.left, r.top, r.right, r.bottom


def _border(hwnd: int) -> tuple[int, int, int, int]:
    outer, inner = wintypes.RECT(), wintypes.RECT()
    _user32.GetWindowRect(hwnd, ctypes.byref(outer))
    if _dwm.DwmGetWindowAttribute(hwnd, DWMWA_EXTENDED_FRAME_BOUNDS, ctypes.byref(inner), ctypes.sizeof(inner)) != 0:
        return 0, 0, 0, 0
    return inner.left - outer.left, inner.top - outer.top, outer.right - inner.right, outer.bottom - inner.bottom


def tile(hwnds: list[int]) -> list[dict[str, int]]:
    """Place windows edge-to-edge in a grid filling the primary monitor's work area."""
    if _user32 is None or not hwnds:
        return []
    with PhysicalPixels():
        left, top, right, bottom = _work_area()
        cols, rows = grid(len(hwnds))
        w, h = (right - left) // cols, (bottom - top) // rows
        placed: list[dict[str, int]] = []
        for i, hwnd in enumerate(hwnds):
            if not _user32.IsWindow(hwnd):
                continue
            c, r = i % cols, i // cols
            _user32.ShowWindow(hwnd, SW_RESTORE)
            x, y = left + c * w, top + r * h
            bl, bt, br, bb = _border(hwnd)
            _user32.SetWindowPos(
                hwnd,
                None,
                x - bl,
                y - bt,
                w + bl + br,
                h + bt + bb,
                SWP_NOZORDER | SWP_SHOWWINDOW,
            )
            placed.append({"x": x, "y": y, "w": w, "h": h})
        return placed


def cell_window(index: int) -> int:
    if _user32 is None:
        return 0
    if 0 <= index < len(LAST_TILED) and _user32.IsWindow(LAST_TILED[index]):
        return LAST_TILED[index]
    return 0


def place(hwnd: int, region: str) -> bool:
    if _user32 is None or region not in REGIONS or not hwnd or not _user32.IsWindow(hwnd):
        return False
    c, r, cols, rows = REGIONS[region]
    with PhysicalPixels():
        left, top, right, bottom = _work_area()
        w, h = (right - left) // cols, (bottom - top) // rows
        _user32.ShowWindow(hwnd, SW_RESTORE)
        x, y = left + c * w, top + r * h
        bl, bt, br, bb = _border(hwnd)
        return bool(
            _user32.SetWindowPos(
                hwnd,
                None,
                x - bl,
                y - bt,
                w + bl + br,
                h + bt + bb,
                SWP_NOZORDER | SWP_SHOWWINDOW,
            )
        )


def _region_at(cx: int, cy: int) -> str:
    left, top, right, bottom = _work_area()
    return f"{'top' if cy < (top + bottom) // 2 else 'bottom'} {'left' if cx < (left + right) // 2 else 'right'}"


def _centre(hwnd: int) -> tuple[int, int]:
    r = wintypes.RECT()
    _user32.GetWindowRect(hwnd, ctypes.byref(r))
    return (r.left + r.right) // 2, (r.top + r.bottom) // 2


def move_to(hwnd: int, region: str) -> bool:
    """Move a window to `region`; if another tiled window sits in that quarter, swap them."""
    if _user32 is None or not hwnd or not _user32.IsWindow(hwnd):
        return False
    if region in ("top left", "top right", "bottom left", "bottom right"):
        with PhysicalPixels():
            old = _region_at(*_centre(hwnd))
            for other in list(LAST_TILED):
                if other != hwnd and _user32.IsWindow(other) and _region_at(*_centre(other)) == region and old != region:
                    place(other, old)
    return place(hwnd, region)


def onto_main_screen(hwnd: int, margin: int = 24, width: int = 320, height: int = 460) -> bool:
    """Keep a small app (e.g. Calculator) visible in the bottom-right corner of the primary monitor."""
    if _user32 is None or not hwnd or not _user32.IsWindow(hwnd):
        return False
    with PhysicalPixels():
        if _user32.IsIconic(hwnd):
            _user32.ShowWindow(hwnd, SW_RESTORE)
        _left, top, right, bottom = _work_area()
        _user32.SetWindowPos(
            hwnd,
            None,
            right - width - margin,
            max(top, bottom - height - margin),
            width,
            height,
            SWP_NOZORDER | SWP_SHOWWINDOW,
        )
        time.sleep(0.12)
        r = wintypes.RECT()
        _user32.GetWindowRect(hwnd, ctypes.byref(r))
        aw, ah = r.right - r.left, r.bottom - r.top
        return bool(
            _user32.SetWindowPos(
                hwnd,
                None,
                right - aw - margin,
                max(top, bottom - ah - margin),
                aw,
                ah,
                SWP_NOZORDER | SWP_SHOWWINDOW,
            )
        )


def title_hints_for_url(url: str) -> list[str]:
    """Words the browser tab title will contain for `url`."""
    u = urlsplit(url if "://" in url else "https://" + url)
    host = (u.hostname or "").removeprefix("www.")
    path = u.path or "/"
    q = parse_qs(u.query)
    query = (q.get("search_query") or q.get("q") or q.get("k") or [""])[0]
    if host == "google.com" and path.startswith("/maps"):
        host = "maps.google.com"
        parts = [unquote_plus(p) for p in path.split("/")[2:] if p]
        if parts and parts[0] == "dir" and len(parts) >= 3:
            query = parts[1]
        elif parts and parts[0] == "search" and len(parts) >= 2:
            query = parts[1]
    if host == "google.com" and path.startswith("/search"):
        name = "google search"
    else:
        name = SITE_NAMES.get(host, host.split(".")[0] if host else "")
    if host == "github.com" and path.strip("/") and not query:
        return [path.strip("/").lower(), "github"]
    if host == "open.spotify.com" and "/search/" in path:
        query = unquote_plus(path.split("/search/", 1)[1])
    return [h for h in (query.strip().lower(), name) if h]


def existing_window(url: str, exclude: tuple[int, ...] = ()) -> int:
    """Return a visible browser window already showing `url` (or same search), else 0."""
    hints = title_hints_for_url(url)
    if not hints:
        return 0
    for hwnd, title in visible_windows():
        t = title.lower()
        if hwnd in exclude or not any(b in t for b in _BROWSER_TITLES):
            continue
        if all(h in t for h in hints):
            return hwnd
    return 0


def is_browser_title(title: str) -> bool:
    t = (title or "").strip().lower()
    return any(b in t for b in _BROWSER_TITLES) or t in _NEW_TAB_TITLES


def is_new_tab_title(title: str) -> bool:
    t = (title or "").strip().lower()
    if not t:
        return False
    for suffix in _BROWSER_TITLES:
        if t.endswith(suffix):
            t = t[: -len(suffix)].strip()
            break
    return t in _NEW_TAB_TITLES or t.startswith(("new tab", "about:blank"))


def remember_browser(hwnd: int, *, new_tab: bool = False) -> None:
    """Remember the browser window the user just opened or used."""
    global LAST_BROWSER_HWND, LAST_NEW_TAB_AT
    if not hwnd:
        return
    LAST_BROWSER_HWND = int(hwnd)
    if new_tab:
        LAST_NEW_TAB_AT = time.monotonic()


def recent_new_tab(max_age_s: float = NEW_TAB_WINDOW_S) -> bool:
    return LAST_NEW_TAB_AT > 0 and (time.monotonic() - LAST_NEW_TAB_AT) < max_age_s


def _is_valid_window(hwnd: int) -> bool:
    if not hwnd or _user32 is None:
        return False
    return bool(_user32.IsWindow(hwnd) and _user32.IsWindowVisible(hwnd))


def open_browser_window(name: str, url: str = "") -> int:
    """Focus an existing window of `name` (chrome/edge/brave/firefox) or launch a new one."""
    if not available():
        return 0
    exe_path = browser_exe(name)
    if not exe_path:
        return 0
    exe = os.path.basename(exe_path).lower()
    existing = windows_of(exe)
    if existing and not url:
        hwnd = existing[0]
        focus_window(hwnd)
        remember_browser(hwnd)
        return hwnd
    before = set(existing)
    profile = last_profile(exe)
    args = [exe_path, "--new-window"]
    if profile:
        args.append(f"--profile-directory={profile}")
    if url:
        args.append(url)
    subprocess.Popen(args, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    end = time.monotonic() + 6.0
    while time.monotonic() < end:
        new = [h for h in windows_of(exe) if h not in before]
        if new:
            hwnd = new[0]
            focus_window(hwnd)
            remember_browser(hwnd)
            return hwnd
        time.sleep(0.06)
    return 0


def open_new_tab(hwnd: int = 0) -> bool:
    """Open a new tab (`Ctrl+T`) in `hwnd` (or the active/last-used browser) and remember it."""
    target = hwnd if _is_valid_window(hwnd) else preferred_browser_window(prefer_active=True)
    if not target:
        return False
    if not focus_window(target):
        return False
    time.sleep(0.06)
    send_key("ctrl", "t")
    time.sleep(0.18)
    remember_browser(target, new_tab=True)
    return True


def same_site_window(url: str) -> int:
    """Return an open browser window already showing the same site (to reuse for a new search)."""
    hints = title_hints_for_url(url)
    site = hints[-1] if hints else ""
    if site not in {v.strip(" /") for v in SITE_NAMES.values()}:
        return 0
    for hwnd, title in visible_windows():
        t = title.lower()
        if any(b in t for b in _BROWSER_TITLES) and site in t and not is_tool_window(hwnd):
            return hwnd
    return 0


def preferred_browser_window(url: str = "", *, prefer_active: bool = False) -> int:
    """Pick the best existing browser window to navigate inside instead of spawning a new one.

    Priority:
    1. If `url` belongs to a known open site (e.g. YouTube) and it's open, reuse it.
    2. If `LAST_BROWSER_HWND` is alive and either showing a New Tab, recently had a new tab
       opened, or `prefer_active` is True, reuse it.
    3. If the front-most real browser window is showing a New Tab or `prefer_active` is True,
       reuse it.
    """
    if not available():
        return 0
    if url and not prefer_active:
        same = same_site_window(url)
        if same:
            return same

    # Check the browser the user most recently interacted with (e.g. just said "open chrome and open a new tab").
    if _is_valid_window(LAST_BROWSER_HWND):
        title = window_title(LAST_BROWSER_HWND)
        if is_browser_title(title) and (prefer_active or recent_new_tab() or is_new_tab_title(title)):
            return LAST_BROWSER_HWND

    # Otherwise check visible browser windows (front-most first).
    for hwnd, title in visible_windows():
        if is_tool_window(hwnd) or not is_browser_title(title):
            continue
        if prefer_active or is_new_tab_title(title):
            return hwnd
        # Only inspect the front-most real browser window unless we already found a blank tab.
        break

    if url and prefer_active:
        same = same_site_window(url)
        if same:
            return same
    return 0


def browser_window_for(words: str = "") -> tuple[int, str]:
    """Return the browser window best matching `words` (e.g. 'video' -> YouTube window)."""
    site_hints = (
        (re.compile(r"\b(?:video|videos|channel|shorts?|playlist|subscribe|youtube)\b"), "youtube"),
        (re.compile(r"\b(?:repo|repository|github|commit|pull request|issue)\b"), "github"),
        (re.compile(r"\b(?:route|map|maps|directions)\b"), "maps"),
        (re.compile(r"\b(?:mail|email|inbox|gmail)\b"), "gmail"),
    )
    browsers = [
        (h, t)
        for h, t in visible_windows()
        if any(b in t.lower() for b in _BROWSER_TITLES) and not is_tool_window(h)
    ]
    low = (words or "").lower()
    for pat, site in site_hints:
        if pat.search(low):
            for hwnd, title in browsers:
                if site in title.lower():
                    return hwnd, title
            break
    return browsers[0] if browsers else (0, "")


def navigate(hwnd: int, target: str) -> bool:
    """Navigate an open browser window via `Ctrl+L` + fast paste/type + Enter.

    Verifies navigation by polling window title or UIA address-bar URL, retrying
    `Ctrl+L` once if neither changes (handles slow cold New Tab pages).
    """
    if not focus_window(hwnd):
        return False
    global LAST_NEW_TAB_AT
    remember_browser(hwnd)
    LAST_NEW_TAB_AT = 0.0
    before_title = window_title(hwnd)
    want_host = (urlsplit(target).hostname or "").removeprefix("www.").lower() if "://" in target else ""

    def _submit() -> None:
        send_key("ctrl", "l")
        time.sleep(0.08)
        if len(target) > 20 and paste_text(target):
            send_key("enter")
        else:
            type_text_fast(target + "\n")

    def _changed() -> bool:
        if window_title(hwnd) != before_title:
            return True
        if want_host:
            try:
                from .browser_tabs import active_tab_url

                cur = active_tab_url(hwnd).lower()
                if cur and want_host in cur:
                    return True
            except Exception:
                pass
        return False

    for attempt in (1, 2):
        _submit()
        time.sleep(0.22 + min(0.55, 0.004 * len(target)))
        end = time.monotonic() + (1.4 if attempt == 1 else 1.8)
        while time.monotonic() < end:
            if _changed():
                return True
            time.sleep(0.06)
        if attempt == 1 and not focus_window(hwnd):
            return False
    return True


def open_tiled(
    count: int,
    urls: list[str] | None = None,
    browser: str = "",
    timeout: float = 12.0,
    reuse: bool = True,
) -> dict:
    """Open `count` browser windows (optionally with `urls`) and tile them cleanly."""
    if not available():
        return {"status": "failed", "error": "Window tiling is only available on Windows."}
    count = max(1, min(int(count), 9))
    exe_path = browser_exe(browser)
    if not exe_path:
        return {"status": "failed", "error": f"Could not find {browser or 'default browser'} on this PC."}
    exe = os.path.basename(exe_path).lower()
    before = set(windows_of(exe))
    url_list = list(urls or [])[:count]
    profile = last_profile(exe)
    t0 = time.monotonic()
    order: list[int] = []
    reused: dict[int, int] = {}

    for i, u in enumerate(url_list):
        if u and reuse:
            h = existing_window(u, exclude=tuple(reused.values()))
            if h:
                reused[i] = h

    for i in range(count):
        if i in reused:
            order.append(reused[i])
            continue
        args = [exe_path, "--new-window"]
        if profile:
            args.append(f"--profile-directory={profile}")
        if i < len(url_list) and url_list[i]:
            args.append(url_list[i])
        subprocess.Popen(args, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        wait_until = time.monotonic() + (6.0 if i == 0 else 3.0)
        while time.monotonic() < wait_until:
            new = [h for h in windows_of(exe) if h not in before and h not in order]
            if new:
                order.append(new[0])
                if i == 0 and not before:
                    # Browser cold-start: pause briefly so the next --new-window doesn't merge as a tab.
                    time.sleep(1.8)
                break
            time.sleep(0.05)

    deadline = time.monotonic() + timeout
    while len(order) < count and time.monotonic() < deadline:
        time.sleep(0.1)
        order += [h for h in windows_of(exe) if h not in before and h not in order]

    if not order:
        return {"status": "failed", "error": "The browser started but no new window appeared in time."}

    order = order[:count]
    LAST_TILED[:] = order
    remember_browser(order[-1])
    tile(order)
    time.sleep(0.45)  # Chromium self-resizes once after opening
    tile(order)
    return {
        "status": "arranged",
        "browser": exe.replace(".exe", ""),
        "windows": len(order),
        "requested": count,
        "layout": "{} x {}".format(*grid(len(order))),
        "hwnds": list(order),
        "seconds": round(time.monotonic() - t0, 1),
    }


def tile_existing(app: str = "", count: int = 0) -> dict:
    """Tile already-open windows of an app (default: default browser)."""
    if not available():
        return {"status": "failed", "error": "Window tiling is only available on Windows."}
    exe_path = browser_exe(app) if (not app or app.lower() in BROWSER_NAMES) else None
    exe = (
        os.path.basename(exe_path).lower()
        if exe_path
        else (app.lower() if app.lower().endswith(".exe") else f"{app.lower()}.exe")
    )
    hs = windows_of(exe)
    if count:
        hs = hs[:count]
    if not hs:
        return {"status": "failed", "error": f"No open {exe.replace('.exe', '')} windows to arrange."}
    chosen = hs[:9]
    LAST_TILED[:] = chosen
    tile(chosen)
    return {
        "status": "arranged",
        "app": exe.replace(".exe", ""),
        "windows": len(chosen),
        "layout": "{} x {}".format(*grid(len(chosen))),
    }


_VISIBLE_CURSOR: bool = True
_CURSOR_SPEED: str = "natural"  # "fast" | "natural" | "demo"

_SPEED_PRESETS: dict[str, tuple[float, float, float, float]] = {
    # preset: (min_dur_s, max_dur_s, arc_ratio, max_arc_px)
    "fast": (0.07, 0.18, 0.03, 20.0),
    "natural": (0.12, 0.38, 0.08, 48.0),
    "demo": (0.28, 0.70, 0.12, 72.0),
}


def set_visible_cursor(enabled: bool) -> None:
    """Enable or disable smooth visible cursor gliding globally."""
    global _VISIBLE_CURSOR
    _VISIBLE_CURSOR = bool(enabled)


def visible_cursor_enabled() -> bool:
    return _VISIBLE_CURSOR


def set_cursor_speed(speed: str) -> None:
    """Configure cursor glide speed preset: 'fast', 'natural', or 'demo'."""
    global _CURSOR_SPEED
    key = (speed or "natural").strip().lower()
    _CURSOR_SPEED = key if key in _SPEED_PRESETS else "natural"


def get_cursor_speed() -> str:
    return _CURSOR_SPEED


def _auto_glide_params(dist: float, speed: str | None = None) -> tuple[float, int, float]:
    """Return `(duration_s, steps, arc_px)` scaled by distance and speed preset."""
    min_d, max_d, ratio, max_arc = _SPEED_PRESETS.get((speed or _CURSOR_SPEED).lower(), _SPEED_PRESETS["natural"])
    frac = max(0.0, min(1.0, dist / 1400.0))
    dur = min_d + (max_d - min_d) * frac
    steps = max(8, min(32, round(dur / 0.015)))
    arc = min(max_arc, dist * ratio) if dist >= 60.0 else 0.0
    return dur, steps, arc


def get_window_rect(hwnd: int) -> tuple[int, int, int, int] | None:
    """Return `(left, top, right, bottom)` in physical pixels for `hwnd`, or None."""
    if _user32 is None or not hwnd or not _is_valid_window(hwnd):
        return None
    with PhysicalPixels():
        rect = (ctypes.c_long * 4)()
        if not _user32.GetWindowRect(int(hwnd), ctypes.byref(rect)):
            return None
        return int(rect[0]), int(rect[1]), int(rect[2]), int(rect[3])


def restore_window_rect(hwnd: int, rect: tuple[int, int, int, int]) -> bool:
    """Restore `hwnd` to an exact `(left, top, right, bottom)` physical pixel rectangle."""
    if _user32 is None or not hwnd or not _is_valid_window(hwnd):
        return False
    left, top, right, bottom = (int(v) for v in rect)
    w, h = right - left, bottom - top
    if w < 40 or h < 40:
        return False
    with PhysicalPixels():
        return bool(_user32.MoveWindow(int(hwnd), left, top, w, h, True))


_mouse_u32 = None


def _call_send_input(inputs: list) -> int:
    """Invoke Win32 SendInput for `windows.INPUT` without mutating `_user32.SendInput.argtypes`."""
    global _mouse_u32
    from .windows import INPUT

    if _mouse_u32 is None:
        u = ctypes.WinDLL("user32", use_last_error=True)
        u.SendInput.argtypes = [wintypes.UINT, ctypes.POINTER(INPUT), ctypes.c_int]
        u.SendInput.restype = wintypes.UINT
        _mouse_u32 = u
    arr = (INPUT * len(inputs))(*inputs)
    return int(_mouse_u32.SendInput(len(inputs), arr, ctypes.sizeof(INPUT)))


def _send_tagged_move(x: int, y: int) -> bool:
    """Move cursor to physical screen `(x, y)` via SendInput tagged with `OUR_TAG`."""
    if _user32 is None:
        return False
    try:
        from .windows import (
            MOUSEEVENTF_ABSOLUTE,
            MOUSEEVENTF_MOVE,
            MOUSEEVENTF_VIRTUALDESK,
            SM_CXVIRTUALSCREEN,
            SM_CYVIRTUALSCREEN,
            SM_XVIRTUALSCREEN,
            SM_YVIRTUALSCREEN,
            _mouse_input,
            normalize_absolute,
        )

        left = int(_user32.GetSystemMetrics(SM_XVIRTUALSCREEN))
        top = int(_user32.GetSystemMetrics(SM_YVIRTUALSCREEN))
        width = int(_user32.GetSystemMetrics(SM_CXVIRTUALSCREEN))
        height = int(_user32.GetSystemMetrics(SM_CYVIRTUALSCREEN))
        if width <= 1 or height <= 1:
            return bool(_user32.SetCursorPos(int(x), int(y)))
        nx, ny = normalize_absolute(float(x), float(y), left, top, width, height)
        inp = _mouse_input(MOUSEEVENTF_MOVE | MOUSEEVENTF_ABSOLUTE | MOUSEEVENTF_VIRTUALDESK, nx, ny)
        if _call_send_input([inp]) == 1:
            return True
    except Exception:
        pass
    return bool(_user32.SetCursorPos(int(x), int(y)))


def _send_tagged_click() -> bool:
    """Send a left mouse click tagged with `OUR_TAG` via SendInput (falls back to mouse_event)."""
    if _user32 is None:
        return False
    try:
        from .windows import MOUSEEVENTF_LEFTDOWN, MOUSEEVENTF_LEFTUP, _mouse_input

        sent = _call_send_input([_mouse_input(MOUSEEVENTF_LEFTDOWN)])
        time.sleep(0.04)
        sent += _call_send_input([_mouse_input(MOUSEEVENTF_LEFTUP)])
        if sent == 2:
            return True
    except Exception:
        pass
    _user32.mouse_event(0x0002, 0, 0, 0, OUR_TAG)  # LEFTDOWN
    time.sleep(0.04)
    _user32.mouse_event(0x0004, 0, 0, 0, OUR_TAG)  # LEFTUP
    return True


def glide_cursor(
    x: int,
    y: int,
    dur: float | None = None,
    steps: int | None = None,
    stop_check=None,
    *,
    arc: bool = True,
) -> bool:
    """Smoothly glide the cursor to `(x, y)` in physical screen pixels.

    Scales duration and a gentle quadratic Bezier arc by travel distance and
    the active `cursor_speed` preset (`fast`, `natural`, `demo`). Uses tagged
    `SendInput` events so `UserInputMonitor` ignores agent motion, and checks
    `stop_check()` on every step for immediate `Esc x2` cancellation.
    """
    if _user32 is None:
        return False
    if stop_check is not None and stop_check():
        return False
    with PhysicalPixels():
        p = (ctypes.c_long * 2)()
        _user32.GetCursorPos(ctypes.byref(p))
        sx, sy = int(p[0]), int(p[1])
        tx, ty = int(x), int(y)
        dx, dy = tx - sx, ty - sy
        dist = math.hypot(dx, dy)
        if dist <= 2.5:
            return True

        auto_dur, auto_steps, auto_arc = _auto_glide_params(dist)
        use_dur = auto_dur if dur is None else max(0.0, float(dur))
        use_steps = auto_steps if steps is None else max(1, int(steps))
        arc_px = auto_arc if (arc and dist >= 60.0) else 0.0

        # Quadratic Bezier control point offset slightly perpendicular to travel line.
        if arc_px > 0.0 and dist > 0.0:
            nx, ny = -dy / dist, dx / dist
            sign = 1.0 if (dx >= 0) else -1.0
            cx = (sx + tx) * 0.5 + nx * arc_px * sign
            cy = (sy + ty) * 0.5 + ny * arc_px * sign
        else:
            cx, cy = (sx + tx) * 0.5, (sy + ty) * 0.5

        dt = use_dur / use_steps
        for i in range(1, use_steps + 1):
            if stop_check is not None and stop_check():
                return False
            t = i / use_steps
            e = t * t * (3 - 2 * t)
            inv = 1.0 - e
            px = inv * inv * sx + 2.0 * inv * e * cx + e * e * tx
            py = inv * inv * sy + 2.0 * inv * e * cy + e * e * ty
            _send_tagged_move(round(px), round(py))
            if dt > 0 and i < use_steps:
                time.sleep(dt)
    return True


def glide_to_window(
    hwnd: int = 0,
    dur: float | None = None,
    steps: int | None = None,
    stop_check=None,
) -> bool:
    """Smoothly glide the cursor to the center of `hwnd` (or the foreground window)."""
    if _user32 is None or not _VISIBLE_CURSOR:
        return False
    if stop_check is not None and stop_check():
        return False
    target = int(hwnd or 0)
    if target <= 0:
        try:
            target = int(_user32.GetForegroundWindow() or 0)
        except Exception:
            return False
    rect = get_window_rect(target)
    if rect is None:
        return False
    left, top, right, bottom = rect
    if right - left < 40 or bottom - top < 40:
        return False
    cx = left + (right - left) // 2
    cy = top + (bottom - top) // 2
    return glide_cursor(cx, cy, dur=dur, steps=steps, stop_check=stop_check)


def glide_to_new_window(
    before_hwnd: int = 0,
    timeout_s: float = 1.4,
    stop_check=None,
) -> int:
    """Wait briefly for a new foreground window (different from `before_hwnd`) and glide to it."""
    if _user32 is None or not _VISIBLE_CURSOR:
        return 0
    deadline = time.monotonic() + max(0.0, float(timeout_s))
    target = 0
    while True:
        if stop_check is not None and stop_check():
            return 0
        try:
            cur = int(_user32.GetForegroundWindow() or 0)
        except Exception:
            cur = 0
        if cur and cur != int(before_hwnd or 0) and _is_valid_window(cur):
            target = cur
            break
        if time.monotonic() >= deadline:
            target = cur if (cur and _is_valid_window(cur)) else 0
            break
        time.sleep(0.05)
    if target:
        glide_to_window(target, stop_check=stop_check)
    return target


def glide_click(x: int, y: int, dur: float = 0.30, stop_check=None) -> bool:
    """Smoothly glide to `(x, y)` and perform a real tagged left click."""
    if _user32 is None:
        return False
    if not glide_cursor(x, y, dur=dur, steps=18, stop_check=stop_check):
        return False
    with PhysicalPixels():
        time.sleep(0.05)
        if stop_check is not None and stop_check():
            return False
        return _send_tagged_click()


def _send_tagged_button(button: str = "left", count: int = 1) -> bool:
    """Send tagged left/right/middle single or double click via SendInput."""
    if _user32 is None:
        return False
    btn = (button or "left").strip().lower()
    clicks = max(1, min(3, int(count)))
    try:
        from .windows import BUTTON_DOWN, BUTTON_UP, _mouse_input

        down_flag = BUTTON_DOWN.get(btn, BUTTON_DOWN["left"])
        up_flag = BUTTON_UP.get(btn, BUTTON_UP["left"])
        for i in range(clicks):
            sent = _call_send_input([_mouse_input(down_flag)])
            time.sleep(0.03)
            sent += _call_send_input([_mouse_input(up_flag)])
            if sent != 2:
                return False
            if i + 1 < clicks:
                time.sleep(0.06)
        return True
    except Exception:
        return False


def glide_click_button(
    x: int,
    y: int,
    *,
    button: str = "left",
    count: int = 1,
    dur: float | None = None,
    stop_check=None,
) -> bool:
    """Smoothly glide to `(x, y)` and click `button` `count` times (tagged)."""
    if _user32 is None:
        return False
    if not glide_cursor(x, y, dur=dur, stop_check=stop_check):
        return False
    with PhysicalPixels():
        time.sleep(0.04)
        if stop_check is not None and stop_check():
            return False
        return _send_tagged_button(button=button, count=count)


def glide_double_click(x: int, y: int, dur: float | None = None, stop_check=None) -> bool:
    return glide_click_button(x, y, button="left", count=2, dur=dur, stop_check=stop_check)


def glide_right_click(x: int, y: int, dur: float | None = None, stop_check=None) -> bool:
    return glide_click_button(x, y, button="right", count=1, dur=dur, stop_check=stop_check)


def glide_hover(x: int, y: int, dur: float | None = None, stop_check=None) -> bool:
    return glide_cursor(x, y, dur=dur, stop_check=stop_check)


def glide_drag(
    x1: int,
    y1: int,
    x2: int,
    y2: int,
    *,
    button: str = "left",
    dur: float = 0.35,
    stop_check=None,
) -> bool:
    """Smoothly drag from `(x1, y1)` to `(x2, y2)`, always releasing the mouse button."""
    if _user32 is None:
        return False
    if not glide_cursor(x1, y1, stop_check=stop_check):
        return False
    from .windows import BUTTON_DOWN, BUTTON_UP, _mouse_input

    btn = (button or "left").strip().lower()
    down_flag = BUTTON_DOWN.get(btn, BUTTON_DOWN["left"])
    up_flag = BUTTON_UP.get(btn, BUTTON_UP["left"])
    with PhysicalPixels():
        if stop_check is not None and stop_check():
            return False
        if _call_send_input([_mouse_input(down_flag)]) != 1:
            return False
        try:
            time.sleep(0.05)
            return glide_cursor(x2, y2, dur=dur, steps=18, stop_check=stop_check, arc=False)
        finally:
            time.sleep(0.03)
            _call_send_input([_mouse_input(up_flag)])


def scroll_at(x: int, y: int, notches: int, *, stop_check=None) -> bool:
    """Move cursor over `(x, y)` and scroll `notches` (positive=up, negative=down)."""
    if _user32 is None:
        return False
    if not glide_cursor(x, y, stop_check=stop_check):
        return False
    if stop_check is not None and stop_check():
        return False
    return scroll_wheel(notches)
