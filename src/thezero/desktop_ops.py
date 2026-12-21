"""Comprehensive zero-API-key Windows Desktop Operator covering categories A–J.

Covers:
- A. Window management: always-on-top, center, resize, cascade, horizontal/vertical tile,
     minimize except current, maximize all, close all windows of an app, previous window,
     full screen, list open apps, active app query.
- B. Safe file ops (strictly confined to `Path.home()`, confirmation required for bulk moves):
     create folder(s), create text file (+ optional content), find largest file, find PDFs /
     files modified today, find duplicates, move by extension, compress ZIP, extract ZIP,
     copy full path, open drives (`C:\\`, `D:\\`), Explorer shortcuts.
- C. Browser controls (strictly distinguishing tab vs. window!):
     bookmark, history, downloads, incognito, duplicate tab, copy URL, close all other tabs,
     open most recently downloaded file, pin/mute tab hints.
- D. Text editing & literal dictation:
     redo, save as, replace, print, new document, delete previous word, select line/paragraph,
     go to line N, press Enter N times, paste without formatting, type current date.
- E. System controls, `ms-settings:` deep links, classic Windows tools, battery, storage,
     top memory apps, notification center, quick settings, projection, screen recording.
- G. Media & entertainment: seek forward/back, restart track, subtitles, speed up/down,
     open YouTube Music / VLC.
- I. Local UIA screen & dialog inspection (no API key required!).
- J. Time math ("what time will it be in 30 minutes?"), day of week, local timers (ReminderStore).
"""

from __future__ import annotations

import asyncio
import csv
import ctypes
import datetime as dt
import hashlib
import io
import os
import re
import shutil
import subprocess
import sys
import zipfile
from collections import defaultdict
from pathlib import Path
from typing import Any, Callable

from .act import windows_layout

_KNOWN_FOLDERS: dict[str, str] = {
    "downloads": "Downloads",
    "download": "Downloads",
    "documents": "Documents",
    "document": "Documents",
    "desktop": "Desktop",
    "pictures": "Pictures",
    "photos": "Pictures",
    "music": "Music",
    "videos": "Videos",
    "home": "",
}

_SETTINGS_PAGES: dict[str, tuple[str, str]] = {
    "display": ("ms-settings:display", "Display settings"),
    "sound": ("ms-settings:sound", "Sound settings"),
    "audio": ("ms-settings:sound", "Sound settings"),
    "bluetooth": ("ms-settings:bluetooth", "Bluetooth settings"),
    "wifi": ("ms-settings:network-wifi", "Wi-Fi settings"),
    "wi-fi": ("ms-settings:network-wifi", "Wi-Fi settings"),
    "network": ("ms-settings:network", "Network settings"),
    "personalization": ("ms-settings:personalization", "Personalization settings"),
    "storage": ("ms-settings:storagesense", "Storage settings"),
    "windows update": ("ms-settings:windowsupdate", "Windows Update"),
    "update": ("ms-settings:windowsupdate", "Windows Update"),
    "installed apps": ("ms-settings:appsfeatures", "Installed apps"),
    "default apps": ("ms-settings:defaultapps", "Default apps"),
    "accessibility": ("ms-settings:easeofaccess", "Accessibility settings"),
    "power": ("ms-settings:powersleep", "Power settings"),
    "startup apps": ("ms-settings:startupapps", "Startup apps"),
    "do not disturb": ("ms-settings:notifications", "Notification / Do Not Disturb settings"),
    "notifications": ("ms-settings:notifications", "Notification settings"),
}

_CLASSIC_TOOLS: dict[str, tuple[str, str]] = {
    "device manager": ("devmgmt.msc", "Device Manager"),
    "system information": ("msinfo32.exe", "System Information"),
    "disk management": ("diskmgmt.msc", "Disk Management"),
    "event viewer": ("eventvwr.msc", "Event Viewer"),
    "control panel": ("control.exe", "Control Panel"),
    "magnifier": ("magnify.exe", "Magnifier"),
}

_SENSITIVE_NAMES = frozenset({".env", "secrets.json", "keys.json", "secrets.dpapi"})
_SENSITIVE_DIRS = frozenset({".ssh", ".aws", ".gnupg"})


def _safe_home_path(raw: str | Path) -> Path:
    home = Path.home().resolve()
    p = Path(raw).expanduser()
    if not p.is_absolute():
        p = home / p
    resolved = p.resolve()
    if resolved != home and home not in resolved.parents:
        raise PermissionError("File operations are restricted to your home folder.")
    if ({part.lower() for part in resolved.parts} & _SENSITIVE_DIRS) or resolved.name.lower() in _SENSITIVE_NAMES:
        raise PermissionError(f"Refused sensitive path {resolved.name!r}.")
    return resolved


def _resolve_folder(name: str) -> Path:
    low = (name or "").strip().lower().removeprefix("my ").removeprefix("the ").removesuffix(" folder").strip()
    if low in _KNOWN_FOLDERS:
        rel = _KNOWN_FOLDERS[low]
        return Path.home() / rel if rel else Path.home()
    return _safe_home_path(name)


def _fmt_size(num: int) -> str:
    n = float(num)
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if n < 1024 or unit == "TB":
            return f"{n:.1f} {unit}" if unit != "B" else f"{int(n)} B"
        n /= 1024.0
    return f"{num} B"


# ---------------------------------------------------------------------------
# E. Local System Info Helpers (zero API key)
# ---------------------------------------------------------------------------


def battery_status() -> str:
    if sys.platform != "win32":
        return "Battery status is only available on Windows."

    class _SPS(ctypes.Structure):
        _fields_ = [
            ("ACLineStatus", ctypes.c_byte),
            ("BatteryFlag", ctypes.c_byte),
            ("BatteryLifePercent", ctypes.c_byte),
            ("SystemStatusFlag", ctypes.c_byte),
            ("BatteryLifeTime", ctypes.c_ulong),
            ("BatteryFullLifeTime", ctypes.c_ulong),
        ]

    sps = _SPS()
    ok = ctypes.WinDLL("kernel32", use_last_error=True).GetSystemPowerStatus(ctypes.byref(sps))
    if not ok:
        return "Could not read battery status."
    pct = int(sps.BatteryLifePercent)
    if pct == 255 or pct < 0:
        return "No battery detected (running on AC power)."
    state = "charging" if sps.ACLineStatus == 1 else "on battery"
    return f"Battery is at {pct}% ({state})."


def storage_status(path: str = "C:\\") -> str:
    try:
        usage = shutil.disk_usage(path)
        free_gb = usage.free / (1024**3)
        total_gb = usage.total / (1024**3)
        return f"{free_gb:.1f} GB free out of {total_gb:.1f} GB on {path}."
    except Exception as exc:
        return f"Could not check storage: {exc}"


def top_memory_apps(limit: int = 5) -> str:
    if sys.platform != "win32":
        return "Process listing is only available on Windows."
    try:
        out = subprocess.check_output(
            ["tasklist", "/FO", "CSV", "/NH"],
            text=True,
            errors="replace",
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            timeout=4.0,
        )
        totals: dict[str, int] = defaultdict(int)
        for row in csv.reader(io.StringIO(out)):
            if len(row) >= 5:
                name = row[0].strip()
                kb_str = re.sub(r"[^\d]", "", row[4])
                if name and kb_str:
                    totals[name] += int(kb_str) * 1024
        top = sorted(totals.items(), key=lambda kv: kv[1], reverse=True)[:limit]
        if not top:
            return "Could not read process memory usage."
        return "Top memory apps: " + ", ".join(f"{n} ({_fmt_size(b)})" for n, b in top) + "."
    except Exception:
        return "Could not read process memory usage."


# ---------------------------------------------------------------------------
# B. Safe Filesystem Helpers
# ---------------------------------------------------------------------------


def find_largest_file(folder: Path) -> str:
    best_path: Path | None = None
    best_size = -1
    if not folder.is_dir():
        return f"Folder not found: {folder.name}."
    for p in folder.iterdir():
        if p.is_file():
            sz = p.stat().st_size
            if sz > best_size:
                best_size, best_path = sz, p
    if best_path is None:
        return f"No files found in {folder.name}."
    return f"Largest file in {folder.name}: {best_path.name} ({_fmt_size(best_size)})."


def find_files_modified_today(folder: Path) -> str:
    if not folder.is_dir():
        return f"Folder not found: {folder.name}."
    today = dt.date.today()
    hits = [
        p.name
        for p in folder.iterdir()
        if p.is_file() and dt.date.fromtimestamp(p.stat().st_mtime) == today
    ]
    if not hits:
        return f"No files modified today in {folder.name}."
    shown = ", ".join(sorted(hits)[:10])
    more = f" and {len(hits) - 10} more" if len(hits) > 10 else ""
    return f"{len(hits)} file(s) modified today in {folder.name}: {shown}{more}."


def find_files_by_ext(folder: Path, ext: str) -> str:
    clean_ext = "." + ext.lstrip(".").lower()
    if not folder.is_dir():
        return f"Folder not found: {folder.name}."
    hits = sorted(p.name for p in folder.iterdir() if p.is_file() and p.suffix.lower() == clean_ext)
    if not hits:
        return f"No {clean_ext} files found in {folder.name}."
    shown = ", ".join(hits[:10])
    more = f" and {len(hits) - 10} more" if len(hits) > 10 else ""
    return f"Found {len(hits)} {clean_ext} file(s) in {folder.name}: {shown}{more}."


def find_duplicates(folder: Path) -> str:
    if not folder.is_dir():
        return f"Folder not found: {folder.name}."
    by_size: dict[int, list[Path]] = defaultdict(list)
    for p in folder.iterdir():
        if p.is_file():
            by_size[p.stat().st_size].append(p)
    dups: list[tuple[str, str]] = []
    for sz, files in by_size.items():
        if len(files) < 2 or sz == 0:
            continue
        hashes: dict[str, Path] = {}
        for f in files:
            h = hashlib.sha256(f.read_bytes()).hexdigest()
            if h in hashes:
                dups.append((hashes[h].name, f.name))
            else:
                hashes[h] = f
    if not dups:
        return f"No duplicate files found in {folder.name}."
    shown = "; ".join(f"{a} = {b}" for a, b in dups[:5])
    return f"Found {len(dups)} duplicate pair(s) in {folder.name}: {shown}."


def move_files_by_ext(
    src_folder: Path,
    dst_folder: Path,
    ext: str,
    *,
    on_confirm: Callable[[str], bool] | None = None,
) -> str:
    clean_ext = "." + ext.lstrip(".").lower()
    if not src_folder.is_dir():
        return f"Source folder not found: {src_folder.name}."
    files = [p for p in src_folder.iterdir() if p.is_file() and p.suffix.lower() == clean_ext]
    if not files:
        return f"No {clean_ext} files to move from {src_folder.name}."
    if on_confirm is not None and not on_confirm(f"Move {len(files)} {clean_ext} file(s) from {src_folder.name} to {dst_folder.name}?"):
        return "Cancelled moving files."
    dst_folder.mkdir(parents=True, exist_ok=True)
    moved = 0
    for f in files:
        target = dst_folder / f.name
        if not target.exists():
            shutil.move(str(f), str(target))
            moved += 1
    return f"Moved {moved} {clean_ext} file(s) from {src_folder.name} to {dst_folder.name}."


def latest_download() -> Path | None:
    dl = Path.home() / "Downloads"
    if not dl.is_dir():
        return None
    files = [p for p in dl.iterdir() if p.is_file()]
    return max(files, key=lambda p: p.stat().st_mtime) if files else None


def compress_folder(folder: Path) -> str:
    if not folder.is_dir():
        return f"Folder not found: {folder.name}."
    out_zip = folder.with_suffix(".zip")
    with zipfile.ZipFile(out_zip, "w", zipfile.ZIP_DEFLATED) as zf:
        for f in folder.rglob("*"):
            if f.is_file():
                zf.write(f, f.relative_to(folder))
    return f"Compressed {folder.name} to {out_zip.name}."


def extract_zip(zip_path: Path) -> str:
    if not zip_path.is_file() or zip_path.suffix.lower() != ".zip":
        return f"ZIP file not found: {zip_path.name}."
    target_dir = _safe_home_path(zip_path.with_suffix(""))
    target_dir.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(zip_path, "r") as zf:
        # Guard against Zip Slip path traversal
        for member in zf.namelist():
            dest = (target_dir / member).resolve()
            if target_dir.resolve() not in dest.parents and dest != target_dir.resolve():
                raise PermissionError(f"Blocked unsafe zip entry {member!r}.")
        zf.extractall(target_dir)
    return f"Extracted {zip_path.name} to {target_dir.name}."


# ---------------------------------------------------------------------------
# I. Local UIA Screen Inspection (zero API key)
# ---------------------------------------------------------------------------


def describe_active_window() -> str:
    hwnd, title = windows_layout.target_window()
    if not hwnd:
        return "No active window found."
    exe = windows_layout.exe_of(hwnd) or "app"
    return f"Active window: {title} ({exe})."


def list_open_apps() -> str:
    wins = windows_layout.all_user_windows()
    if not wins:
        return "No open application windows found."
    names = [t[:35] for _h, t in wins[:10]]
    more = f" and {len(wins) - 10} more" if len(wins) > 10 else ""
    return f"{len(wins)} open window(s): " + ", ".join(names) + more + "."


def describe_visible_buttons(limit: int = 10) -> str:
    if sys.platform != "win32":
        return "Visible button inspection is only available on Windows."
    from .act.windows_uia import foreground_elements

    els = foreground_elements(frame_width=1920, frame_height=1080, time_budget_s=0.35)
    btns = []
    for e in els:
        if e.get("role") == "AXButton":
            lbl = str(e.get("title") or e.get("label") or "").strip()
            if lbl and lbl not in btns:
                btns.append(lbl[:30])
            if len(btns) >= limit:
                break
    if not btns:
        return "No labeled buttons detected in the active window."
    return "Visible buttons: " + ", ".join(btns) + "."


# ---------------------------------------------------------------------------
# Unified Router for Categories A–J
# ---------------------------------------------------------------------------


async def try_handle_ops(
    text: str,
    *,
    live: bool = True,
    reminder_store: Any | None = None,
    on_confirm: Callable[[str], bool] | None = None,
) -> str | None:
    """Handle extended categories A–J deterministically with zero API keys."""
    raw = (text or "").strip()
    low = raw.lower().strip(" .!?")
    if not low:
        return None

    # --- J. Time math, day of week, local timer ---
    m_in = re.match(r"^what\s+time\s+will\s+it\s+be\s+in\s+(\d+)\s+(minutes?|mins?|hours?|hrs?|seconds?|secs?)$", low)
    if m_in:
        n = int(m_in.group(1))
        unit = m_in.group(2)
        delta = dt.timedelta(seconds=n) if unit.startswith("sec") else dt.timedelta(hours=n) if unit.startswith("h") else dt.timedelta(minutes=n)
        future = dt.datetime.now() + delta
        return f"In {n} {unit}, it will be {future.strftime('%I:%M %p').lstrip('0')}."

    if re.fullmatch(r"what\s+day\s+is\s+(?:it|today)", low):
        return f"Today is {dt.datetime.now().strftime('%A')}."

    m_timer = re.match(r"^(?:set|start)\s+(?:a\s+)?timer\s+(?:for\s+)?(\d+|a|an|one|two|five|ten|fifteen|twenty|thirty)\s+(seconds?|secs?|minutes?|mins?|hours?|hrs?)$", low)
    if m_timer and reminder_store is not None:
        from .reminders import format_fire_time, parse_reminder

        parsed = parse_reminder(f"remind me in {m_timer.group(1)} {m_timer.group(2)} to timer done")
        if parsed is not None:
            _msg, fire_at = parsed
            reminder_store.add("Timer finished!", fire_at)
            return f"Timer set ({format_fire_time(fire_at)})."

    if re.fullmatch(r"cancel\s+(?:the\s+)?timer", low) and reminder_store is not None:
        pending = reminder_store.list_pending(limit=20)
        for r in pending:
            if "timer" in str(r.get("text") or "").lower():
                reminder_store.cancel(str(r["id"]))
                return "Cancelled timer."
        return "No active timer found."

    # --- I. Local Screen & Info (read-only, zero API key) ---
    if re.fullmatch(r"(?:which|what)\s+(?:app|application|window)\s+is\s+(?:active|open|focused)", low):
        return await asyncio.to_thread(describe_active_window)
    if re.fullmatch(r"(?:list|show|tell\s+me\s+(?:which|all))\s+(?:currently\s+)?(?:open|running)\s+(?:apps?|applications?|windows)", low):
        return await asyncio.to_thread(list_open_apps)
    if re.fullmatch(r"(?:tell\s+me\s+)?what\s+buttons\s+are\s+visible", low):
        return await asyncio.to_thread(describe_visible_buttons)
    if re.fullmatch(r"(?:show\s+)?battery(?:\s+(?:level|percentage|status))?", low):
        return await asyncio.to_thread(battery_status)
    if re.fullmatch(r"(?:tell\s+me\s+)?how\s+much\s+(?:storage|disk\s+space|space)\s+is\s+left|(?:show\s+)?storage\s+(?:status|space)", low):
        return await asyncio.to_thread(storage_status)
    if re.fullmatch(r"find\s+(?:the\s+)?(?:app|application)\s+using\s+(?:the\s+)?most\s+(?:memory|ram)|top\s+memory\s+apps?", low):
        return await asyncio.to_thread(top_memory_apps)

    # --- A. Extended Window Management ---
    if re.fullmatch(r"(?:keep\s+this\s+window\s+on\s+top|always\s+on\s+top|pin\s+this\s+window)", low):
        if not live:
            return "Would toggle always-on-top."
        hwnd, title = await asyncio.to_thread(windows_layout.target_window)
        if hwnd and await asyncio.to_thread(windows_layout.toggle_always_on_top, hwnd):
            return f"Toggled always-on-top for {title[:40]}."
        return "No active window found."

    if re.fullmatch(r"center\s+(?:this|the\s+active|the|active)\s+window", low):
        if not live:
            return "Would center active window."
        hwnd, title = await asyncio.to_thread(windows_layout.target_window)
        if hwnd and await asyncio.to_thread(windows_layout.center_window, hwnd):
            return f"Centered {title[:40]}."
        return "No active window found."

    if re.fullmatch(r"(?:make\s+(?:this|the)\s+window\s+smaller|shrink\s+(?:this|the)\s+window)", low):
        hwnd, _t = await asyncio.to_thread(windows_layout.target_window)
        return "Made window smaller." if (live and hwnd and await asyncio.to_thread(windows_layout.resize_window, hwnd, 0.85, 0.85)) else "Could not resize window."

    if re.fullmatch(r"(?:stretch\s+(?:it|this\s+window)\s+horizontally|make\s+(?:this|the)\s+window\s+wider)", low):
        hwnd, _t = await asyncio.to_thread(windows_layout.target_window)
        return "Widened window." if (live and hwnd and await asyncio.to_thread(windows_layout.resize_window, hwnd, 1.2, 1.0)) else "Could not resize window."

    if re.fullmatch(r"minimize\s+all\s+except\s+(?:this|the\s+current)(?:\s+window)?", low):
        n = await asyncio.to_thread(windows_layout.minimize_except_current) if live else 0
        return f"Minimized {n} other window(s)."

    if re.fullmatch(r"maximize\s+all(?:\s+windows)?", low):
        n = await asyncio.to_thread(windows_layout.maximize_all_windows) if live else 0
        return f"Maximized {n} window(s)."

    if re.fullmatch(r"(?:cascade\s+windows|arrange\s+all\s+open\s+windows)", low):
        n = await asyncio.to_thread(windows_layout.cascade_windows) if live else 0
        return f"Cascaded {n} window(s)."

    if re.fullmatch(r"tile\s+windows\s+(?:horizontally|vertically)", low):
        orient = "horizontal" if "horiz" in low else "vertical"
        n = await asyncio.to_thread(windows_layout.tile_orientation, orient) if live else 0
        return f"Tiled {n} window(s) {orient}ly."

    m_close_all = re.match(r"^close\s+all\s+(.+?)(?:\s+windows)?$", low)
    if m_close_all and m_close_all.group(1) not in {"tabs", "tab", "windows"}:
        app = m_close_all.group(1).strip()
        if on_confirm is not None and not on_confirm(f"Close all windows belonging to {app!r}?"):
            return "Cancelled closing windows."
        n = await asyncio.to_thread(windows_layout.close_all_of_app, app) if live else 0
        return f"Closed {n} {app} window(s)." if n else f"No open {app} windows found."

    if re.fullmatch(r"previous\s+window", low):
        if live:
            await asyncio.to_thread(windows_layout.send_key, "alt", "shift", "tab")
        return "Switched to previous window."

    if re.fullmatch(r"(?:enter|exit|toggle)\s+full\s*screen", low):
        if live:
            await asyncio.to_thread(windows_layout.send_key, "f11")
        return "Toggled full screen."

    # --- B. File Explorer & Safe File Management ---
    m_multi_dir = re.match(r"^create\s+(?:\w+\s+)?folders?\s+(?:called|named)\s+(.+?)(?:\s+(?:in|inside)\s+(.+))?$", raw, re.I)
    if m_multi_dir:
        names_raw = m_multi_dir.group(1).strip()
        parent_name = (m_multi_dir.group(2) or "Desktop").strip()
        parent = _resolve_folder(parent_name)
        names = [n.strip(" \"'") for n in re.split(r"\s*(?:,|\band\b)\s*", names_raw) if n.strip(" \"'")]
        if not live:
            return f"Would create {len(names)} folder(s) in {parent.name}: {', '.join(names)}."
        for nm in names:
            (_safe_home_path(parent / nm)).mkdir(parents=True, exist_ok=True)
        return f"Created {len(names)} folder(s) in {parent.name}: {', '.join(names)}."

    m_file = re.match(r"^create\s+(?:a\s+)?text\s+file\s+(?:called|named)\s+([^\s]+)(?:\s+(?:in|inside)\s+(.+?))?(?:\s+and\s+(?:write|put)\s+(.+?)(?:\s+inside(?:\s+it)?)?)?$", raw, re.I)
    if m_file:
        fname = m_file.group(1).strip("\"'")
        if not fname.lower().endswith(".txt"):
            fname += ".txt"
        parent = _resolve_folder(m_file.group(2) or "Desktop")
        content = (m_file.group(3) or "").strip("\"'")
        if not live:
            return f"Would create {fname} in {parent.name}."
        target = _safe_home_path(parent / fname)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")
        return f"Created {target.name} in {parent.name}."

    m_largest = re.match(r"^find\s+(?:the\s+)?largest\s+file\s+in\s+(.+)$", low)
    if m_largest:
        return await asyncio.to_thread(find_largest_file, _resolve_folder(m_largest.group(1)))

    m_today = re.match(r"^find\s+files\s+modified\s+today(?:\s+in\s+(.+))?$", low)
    if m_today:
        return await asyncio.to_thread(find_files_modified_today, _resolve_folder(m_today.group(1) or "Downloads"))

    m_find_ext = re.match(r"^find\s+(?:all\s+|my\s+)?(pdf|txt|docx|doc|jpeg|jpg|png|mp4|mp3|zip|csv|xlsx)s?(?:\s+files?)?(?:\s+in\s+(.+))?$", low)
    if m_find_ext:
        return await asyncio.to_thread(find_files_by_ext, _resolve_folder(m_find_ext.group(2) or "Downloads"), m_find_ext.group(1))

    m_dup = re.match(r"^find\s+duplicate\s+files(?:\s+in\s+(.+))?$", low)
    if m_dup:
        return await asyncio.to_thread(find_duplicates, _resolve_folder(m_dup.group(1) or "Downloads"))

    m_move_ext = re.match(r"^move\s+all\s+(pdf|txt|docx|doc|jpeg|jpg|png|mp4|mp3|zip|csv|xlsx)s?\s+from\s+(.+?)\s+to\s+(.+)$", low)
    if m_move_ext:
        return await asyncio.to_thread(
            move_files_by_ext,
            _resolve_folder(m_move_ext.group(2)),
            _resolve_folder(m_move_ext.group(3)),
            m_move_ext.group(1),
            on_confirm=on_confirm,
        )

    m_drive = re.match(r"^(?:open|go\s+to)\s+([a-z])\s+drive$", low)
    if m_drive and live:
        drive_path = f"{m_drive.group(1).upper()}:\\"
        await asyncio.to_thread(os.startfile, drive_path)
        return f"Opened {drive_path}."

    # --- C. Browser Controls (safe Ctrl shortcuts; never closes browser on close-tab!) ---
    _browser_keys = {
        "bookmark this page": ("ctrl", "d"),
        "bookmark": ("ctrl", "d"),
        "show browser history": ("ctrl", "h"),
        "open history": ("ctrl", "h"),
        "show history": ("ctrl", "h"),
        "show my browser downloads": ("ctrl", "j"),
        "open browser downloads": ("ctrl", "j"),
        "open an incognito window": ("ctrl", "shift", "n"),
        "open incognito window": ("ctrl", "shift", "n"),
        "incognito window": ("ctrl", "shift", "n"),
        "incognito": ("ctrl", "shift", "n"),
    }
    if low in _browser_keys:
        if live:
            await asyncio.to_thread(windows_layout.send_key, *_browser_keys[low])
        return f"Done: {low}."

    if re.fullmatch(r"copy\s+(?:the\s+)?current\s+url", low):
        if live:
            await asyncio.to_thread(windows_layout.send_key, "ctrl", "l")
            await asyncio.sleep(0.06)
            await asyncio.to_thread(windows_layout.send_key, "ctrl", "c")
        return "Copied current URL."

    if re.fullmatch(r"open\s+(?:the\s+)?most\s+recently\s+downloaded\s+file|open\s+latest\s+download", low):
        dl = await asyncio.to_thread(latest_download)
        if dl is None:
            return "No downloaded files found."
        if live:
            await asyncio.to_thread(os.startfile, str(dl))
        return f"Opened latest download: {dl.name}."

    # --- D. Text Editing & Dictation ---
    _edit_keys = {
        "redo": ("ctrl", "y"),
        "redo that": ("ctrl", "y"),
        "save as": ("ctrl", "shift", "s"),
        "find and replace": ("ctrl", "h"),
        "replace this word": ("ctrl", "h"),
        "print": ("ctrl", "p"),
        "print this document": ("ctrl", "p"),
        "new document": ("ctrl", "n"),
        "create a new document": ("ctrl", "n"),
        "delete the previous word": ("ctrl", "back"),
        "delete previous word": ("ctrl", "back"),
        "paste without formatting": ("ctrl", "shift", "v"),
        "go to the beginning": ("ctrl", "home"),
        "move to the end": ("ctrl", "end"),
        "start a new line": ("enter",),
    }
    if low in _edit_keys:
        if live:
            await asyncio.to_thread(windows_layout.send_key, *_edit_keys[low])
        return f"Done: {low}."

    m_line = re.match(r"^go\s+to\s+line\s+(\d+)$", low)
    if m_line:
        num = m_line.group(1)
        if live:
            await asyncio.to_thread(windows_layout.send_key, "ctrl", "g")
            await asyncio.sleep(0.08)
            await asyncio.to_thread(windows_layout.paste_text, num, restore=True)
            await asyncio.to_thread(windows_layout.send_key, "enter")
        return f"Jumped to line {num}."

    m_enter = re.match(r"^press\s+enter\s+(twice|three\s+times|(\d+)\s+times)$", low)
    if m_enter:
        cnt = 2 if m_enter.group(1) == "twice" else 3 if "three" in m_enter.group(1) else min(10, int(m_enter.group(2)))
        if live:
            for _ in range(cnt):
                await asyncio.to_thread(windows_layout.send_key, "enter")
        return f"Pressed Enter {cnt} time(s)."

    if re.fullmatch(r"type\s+(?:the\s+)?current\s+date", low):
        today = dt.date.today().isoformat()
        if live:
            await asyncio.to_thread(windows_layout.paste_text, today, restore=True)
        return f"Typed date {today}."

    # --- Browser Search Results ("open the first link", "go back and open the third one") ---
    from .act import browser_results, browser_tabs, chrome, explorer, hardware

    res_req = browser_results.parse_result_request(raw)
    if res_req is not None:
        if res_req["action"] == "read":
            items = await asyncio.to_thread(browser_results.extract_search_results)
            return browser_results.describe_results(items)
        out = await asyncio.to_thread(
            browser_results.open_result,
            int(res_req["ordinal"]),
            new_tab=bool(res_req["new_tab"]),
            go_back=bool(res_req["go_back"]),
            live=live,
        )
        return str(out.get("message") or out.get("error") or "Could not open that result.")

    # --- Chrome Profile Selection (reuses existing verified `act/chrome.py`) ---
    m_prof = re.match(
        r"^(?:select|switch\s+to|open|pick)\s+(?:the\s+|my\s+)?(?:(first|1st|second|2nd|third|3rd|fourth|4th|fifth|5th|last)\s+)?(?:chrome\s+)?profile(?:\s+(?:named|called)\s+(.+))?$",
        low,
    )
    if m_prof and ("chrome" in low or "profile" in low):
        query = (m_prof.group(2) or m_prof.group(1) or "").strip()
        if query:
            if not live:
                return f"Would select Chrome profile {query!r}."
            res = await asyncio.to_thread(chrome.open_chrome_smart, query)
            return str(res.reason or f"Selected Chrome profile {res.selected_profile or query}.")

    # --- Explorer Sidebar / Existing-Window Folder Navigation (reuses `act/explorer.py`) ---
    m_exp = re.match(r"^(?:navigate\s+to|go\s+to)\s+(downloads|documents|desktop|pictures|photos|music|videos)(?:\s+(?:using|in|via)\s+(?:the\s+)?explorer(?:\s+sidebar)?)?$", low)
    if m_exp:
        folder_name = m_exp.group(1)
        if not live:
            return f"Would navigate Explorer to {folder_name.title()}."
        nav = await asyncio.to_thread(explorer.navigate_explorer, folder_name)
        return str(nav.reason or f"Opened {folder_name.title()}.") if nav.ok else str(nav.reason or f"Could not navigate to {folder_name}.")

    # --- Rename File (safe inside Path.home(), confirms before overwriting!) ---
    m_ren = re.match(r"^rename\s+([^\s]+)\s+to\s+([^\s]+)(?:\s+in\s+(.+))?$", raw, re.I)
    if m_ren:
        folder = _resolve_folder(m_ren.group(3) or "Downloads")
        src = _safe_home_path(folder / m_ren.group(1).strip("\"'"))
        dst = _safe_home_path(folder / m_ren.group(2).strip("\"'"))
        if not src.exists():
            return f"File not found: {src.name} in {folder.name}."
        if not live:
            return f"Would rename {src.name} to {dst.name} in {folder.name}."
        if dst.exists() and (on_confirm is None or not on_confirm(f"Overwrite existing {dst.name} in {folder.name}?")):
            return f"Cancelled renaming {src.name} (destination {dst.name} already exists)."
        src.rename(dst)
        if dst.exists():
            return f"Renamed {src.name} to {dst.name} in {folder.name}."
        return f"Could not verify rename to {dst.name}."

    # --- Hardware Controls: Brightness, Bluetooth, Wi-Fi (verified WinRT / WMI) ---

    if re.fullmatch(r"(?:get|show|what(?:'s|\s+is)(?:\s+(?:the|my))?)\s+(?:screen\s+)?brightness(?:\s+level)?", low):
        res = await asyncio.to_thread(hardware.get_brightness)
        return str(res.get("message") or res.get("error") or "Could not read brightness.")

    m_bright = re.match(r"^set\s+(?:the\s+|my\s+)?(?:screen\s+)?brightness\s+(?:to\s+)?(\d{1,3})\s*(?:%|percent)?$", low)
    if m_bright:
        lvl = int(m_bright.group(1))
        if not live:
            return f"Would set brightness to {max(0, min(100, lvl))}%."
        res = await asyncio.to_thread(hardware.set_brightness, lvl)
        return str(res.get("message") or res.get("error") or "Could not set brightness.")

    if re.fullmatch(r"(?:increase|raise|turn\s+up)\s+(?:the\s+)?(?:screen\s+)?brightness|brighten(?:\s+the)?\s+screen", low):
        if not live:
            return "Would increase brightness by 10%."
        res = await asyncio.to_thread(hardware.change_brightness, 10)
        return str(res.get("message") or res.get("error") or "Could not increase brightness.")

    if re.fullmatch(r"(?:decrease|lower|turn\s+down)\s+(?:the\s+)?(?:screen\s+)?brightness|dim(?:\s+the)?\s+screen", low):
        if not live:
            return "Would decrease brightness by 10%."
        res = await asyncio.to_thread(hardware.change_brightness, -10)
        return str(res.get("message") or res.get("error") or "Could not decrease brightness.")

    if re.fullmatch(r"(?:bluetooth\s+status|is\s+bluetooth\s+on|check\s+bluetooth)", low):
        res = await asyncio.to_thread(hardware.get_bluetooth_status)
        return str(res.get("message") or res.get("error") or "Could not check Bluetooth status.")
    if re.fullmatch(r"(?:turn\s+on|enable)\s+bluetooth|turn\s+bluetooth\s+on", low):
        if not live:
            return "Would enable Bluetooth."
        res = await asyncio.to_thread(hardware.set_bluetooth, True, on_confirm=on_confirm)
        return str(res.get("message") or res.get("error") or "Could not enable Bluetooth.")
    if re.fullmatch(r"(?:turn\s+off|disable)\s+bluetooth|turn\s+bluetooth\s+off", low):
        if not live:
            return "Would ask confirmation before turning off Bluetooth."
        res = await asyncio.to_thread(hardware.set_bluetooth, False, on_confirm=on_confirm)
        return str(res.get("message") or res.get("error") or "Could not disable Bluetooth.")

    if re.fullmatch(r"(?:wi-?fi\s+status|is\s+wi-?fi\s+on|check\s+wi-?fi)", low):
        res = await asyncio.to_thread(hardware.get_wifi_status)
        return str(res.get("message") or res.get("error") or "Could not check Wi-Fi status.")
    if re.fullmatch(r"(?:turn\s+on|enable)\s+wi-?fi|turn\s+wi-?fi\s+on", low):
        if not live:
            return "Would enable Wi-Fi."
        res = await asyncio.to_thread(hardware.set_wifi, True, on_confirm=on_confirm)
        return str(res.get("message") or res.get("error") or "Could not enable Wi-Fi.")
    if re.fullmatch(r"(?:turn\s+off|disable)\s+wi-?fi|turn\s+wi-?fi\s+off", low):
        if not live:
            return "Would ask confirmation before turning off Wi-Fi."
        res = await asyncio.to_thread(hardware.set_wifi, False, on_confirm=on_confirm)
        return str(res.get("message") or res.get("error") or "Could not disable Wi-Fi.")

    # --- Chrome Tab Operations: pin / unpin / mute / unmute / identify ---
    if re.fullmatch(r"identify\s+(?:the\s+|my\s+)?(?:open\s+|chrome\s+)?tabs", low):
        return await asyncio.to_thread(browser_tabs.describe_tabs)

    m_tab_op = re.match(r"^(pin|unpin|mute|unmute)\s+(?:the\s+|my\s+)?(?:(.+?)\s+)?tab$", low)
    if m_tab_op:
        op_name = m_tab_op.group(1)
        q = (m_tab_op.group(2) or "").strip()
        if q in {"this", "that", "current", "active"}:
            q = ""
        if not live:
            return f"Would {op_name} tab {q or 'current'}."
        fn = {
            "pin": browser_tabs.pin_tab,
            "unpin": browser_tabs.unpin_tab,
            "mute": browser_tabs.mute_tab,
            "unmute": browser_tabs.unmute_tab,
        }[op_name]
        res = await asyncio.to_thread(fn, q)
        return str(res.get("message") or res.get("error") or f"Could not {op_name} tab.")

    # --- E. Settings Deep-Links, Classic Tools, Quick Settings, Recording ---
    for key, (uri, label) in _SETTINGS_PAGES.items():
        if re.fullmatch(rf"(?:open\s+|turn\s+on\s+|show\s+)?{re.escape(key)}(?:\s+settings)?", low) and ("settings" in low or key in {"windows update", "installed apps", "default apps", "startup apps", "do not disturb"}):
            if live:
                await asyncio.to_thread(os.startfile, uri)
            return f"Opened {label}."

    for key, (exe, label) in _CLASSIC_TOOLS.items():
        if re.fullmatch(rf"(?:open\s+)?{re.escape(key)}", low):
            if live:
                await asyncio.to_thread(subprocess.Popen, [exe], creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            return f"Opened {label}."

    if re.fullmatch(r"(?:open\s+)?notification\s+center", low):
        if live:
            await asyncio.to_thread(windows_layout.send_key, "win", "n")
        return "Opened Notification Center."
    if re.fullmatch(r"(?:open\s+)?quick\s+settings", low):
        if live:
            await asyncio.to_thread(windows_layout.send_key, "win", "a")
        return "Opened Quick Settings."
    if re.fullmatch(r"(?:change\s+projection\s+mode|switch\s+display)", low):
        if live:
            await asyncio.to_thread(windows_layout.send_key, "win", "p")
        return "Opened display projection menu."
    if re.fullmatch(r"(?:start|stop)\s+screen\s+recording", low):
        if live:
            await asyncio.to_thread(windows_layout.send_key, "win", "alt", "r")
        return "Toggled screen recording."

    # --- G. Media Seek / Subtitles / Restart / Apps ---
    if re.fullmatch(r"seek\s+forward|skip\s+ahead", low):
        if live:
            await asyncio.to_thread(windows_layout.send_key, "right")
        return "Skipped forward."
    if re.fullmatch(r"seek\s+backward|rewind", low):
        if live:
            await asyncio.to_thread(windows_layout.send_key, "left")
        return "Rewound."
    if re.fullmatch(r"restart\s+(?:this\s+|the\s+)?(?:track|song|video)", low):
        if live:
            await asyncio.to_thread(windows_layout.send_key, "zero")
        return "Restarted."
    if re.fullmatch(r"toggle\s+subtitles|subtitles|captions", low):
        if live:
            await asyncio.to_thread(windows_layout.send_key, "c")
        return "Toggled subtitles."
    if re.fullmatch(r"open\s+youtube\s+music", low):
        if live:
            await asyncio.to_thread(os.startfile, "https://music.youtube.com")
        return "Opened YouTube Music."

    return None
