"""Windows File Explorer UIA navigation, existing-window reuse, and folder verification."""

from __future__ import annotations

import ctypes
import os
import sys
import time
from ctypes import wintypes
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

from .events import OSEvent
from .windows_uia import (
    _make_guid,
    focus_window,
    foreground_elements,
    invoke_uia_element,
    list_top_windows,
)

# Known Folder GUIDs for SHGetKnownFolderPath (handles redirected/OneDrive folders too).
_KNOWN_FOLDER_GUIDS: dict[str, tuple[str, str]] = {
    "downloads": ("374DE290-123F-4565-9164-39C4925E467B", "Downloads"),
    "documents": ("FDD39AD0-238F-46AF-ADB4-6C85480369C7", "Documents"),
    "desktop": ("B4BFCC3A-DB2C-424C-B029-7FE99A87C641", "Desktop"),
    "pictures": ("33E28130-4E1E-4676-835A-98395C3BC3BB", "Pictures"),
    "music": ("4BD8D571-6D19-48D3-BE97-422220080E43", "Music"),
    "videos": ("18989B1D-99B5-455B-841C-AB7C74E4DDFC", "Videos"),
}

_FOLDER_SYNONYMS: dict[str, str] = {
    "download": "downloads",
    "downloads": "downloads",
    "document": "documents",
    "documents": "documents",
    "desktop": "desktop",
    "picture": "pictures",
    "pictures": "pictures",
    "photos": "pictures",
    "music": "music",
    "video": "videos",
    "videos": "videos",
}


def resolve_known_folder(name: str) -> tuple[Path | None, str]:
    """Resolve a folder name/alias or filesystem path to `(Path, label)`."""
    raw = (name or "").strip().strip('"').strip("'")
    if not raw:
        return None, ""
    low = raw.lower()
    canon = _FOLDER_SYNONYMS.get(low)
    if canon and canon in _KNOWN_FOLDER_GUIDS:
        guid_str, label = _KNOWN_FOLDER_GUIDS[canon]
        if sys.platform == "win32":
            try:
                shell32 = ctypes.WinDLL("shell32", use_last_error=True)
                ole32 = ctypes.OleDLL("ole32")
                p_out = ctypes.c_void_p()
                guid = _make_guid(guid_str)
                hr = shell32.SHGetKnownFolderPath(ctypes.byref(guid), 0, None, ctypes.byref(p_out))
                if hr == 0 and p_out.value:
                    try:
                        resolved = Path(ctypes.wstring_at(p_out.value))
                        if resolved.exists():
                            return resolved, label
                    finally:
                        ole32.CoTaskMemFree(p_out)
            except Exception:
                pass
        fallback = Path.home() / label
        return (fallback if fallback.exists() else None), label

    try:
        expanded = Path(os.path.expandvars(raw)).expanduser()
        if expanded.exists() and expanded.is_dir():
            return expanded.resolve(), expanded.name or str(expanded)
    except Exception:
        pass
    return None, raw


def is_folder_target(name: str) -> bool:
    raw = (name or "").strip().strip('"').strip("'")
    if not raw:
        return False
    if raw.lower() in _FOLDER_SYNONYMS:
        return True
    p, _ = resolve_known_folder(raw)
    return p is not None and p.is_dir()


@dataclass
class ExplorerNavResult:
    ok: bool
    verified: bool
    method: str  # already_at_folder | uia_sidebar_select | uia_sidebar_invoke | uia_sidebar_click | address_bar | startfile
    reused_window: bool
    already_open: bool
    hwnd: int = 0
    path: str = ""
    title: str = ""
    reason: str = ""
    retries: int = 0


def _read_window_title(hwnd: int) -> str:
    if sys.platform != "win32" or not hwnd:
        return ""
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    n = int(user32.GetWindowTextLengthW(wintypes.HWND(hwnd)) or 0)
    if n <= 0:
        return ""
    buf = ctypes.create_unicode_buffer(n + 1)
    user32.GetWindowTextW(wintypes.HWND(hwnd), buf, n + 1)
    return buf.value.strip()


def find_explorer_windows(list_windows_fn: Callable[[], list[dict[str, Any]]] | None = None) -> list[dict[str, Any]]:
    """Return open File Explorer windows sorted foreground-first."""
    wins = (list_windows_fn or list_top_windows)()
    out = [
        w
        for w in wins
        if (w.get("class") in {"CabinetWClass", "ExploreWClass"})
        or (str(w.get("exe") or "").lower() == "explorer.exe" and w.get("title") and "File Explorer" in w.get("title", ""))
    ]
    out.sort(key=lambda w: (0 if w.get("foreground") else 1, 1 if w.get("minimized") else 0))
    return out


def read_explorer_path(hwnd: int) -> str:
    """Best-effort UIA Address bar / window title inspection for Explorer `hwnd`."""
    if not hwnd or sys.platform != "win32":
        return ""
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    sw = int(user32.GetSystemMetrics(0) or 1920)
    sh = int(user32.GetSystemMetrics(1) or 1080)
    els = foreground_elements(
        frame_width=sw,
        frame_height=sh,
        hwnd=hwnd,
        max_elements=80,
        max_nodes=500,
        max_depth=10,
        time_budget_s=0.18,
    )
    for item in els:
        aid = str(item.get("id") or "").lower()
        ttl = str(item.get("title") or "").strip()
        val = str(item.get("value") or "").strip()
        if "address" in aid or ttl.lower().startswith("address:"):
            cand = val or ttl.split(":", 1)[-1].strip()
            if cand and (":" in cand or cand.startswith("\\\\")):
                return cand
    return ""


def explorer_matches_folder(
    win_title: str,
    cur_path: str,
    target_path: Path | None,
    label: str,
) -> bool:
    """True when Explorer window title or UIA path indicates `target_path` / `label` is open."""
    want_path = str(target_path).lower().rstrip("\\/") if target_path else ""
    cur_low = (cur_path or "").strip().lower().rstrip("\\/")
    if want_path and cur_low:
        if cur_low == want_path:
            return True
    lbl_low = (label or (target_path.name if target_path else "")).strip().lower()
    if not lbl_low:
        return False
    lead = (win_title or "").split(" - File Explorer")[0].strip().lower()
    if lead == lbl_low or (want_path and lead == want_path):
        return True
    if target_path and lbl_low == target_path.name.lower() and lead.endswith(f"\\{lbl_low}"):
        return True
    return False


def _send_ctrl_l_and_path(backend, path_text: str) -> None:
    """Navigate open File Explorer window via Ctrl+L address bar."""
    # Ctrl+L focuses Explorer address bar
    backend.post(OSEvent("key_down", key="control"))
    backend.post(OSEvent("key_down", key="l"))
    backend.post(OSEvent("key_up", key="l"))
    backend.post(OSEvent("key_up", key="control"))
    time.sleep(0.08)
    backend.post(OSEvent("unicode", text=path_text))
    time.sleep(0.05)
    backend.post(OSEvent("key_down", key="return"))
    backend.post(OSEvent("key_up", key="return"))


def _click_point(backend, x: float, y: float) -> None:
    backend.post(OSEvent("mouse_down", float(x), float(y), button="left"))
    time.sleep(0.02)
    backend.post(OSEvent("mouse_up", float(x), float(y), button="left"))


def _poll_explorer_location(
    hwnd: int,
    target_path: Path | None,
    label: str,
    *,
    timeout_s: float,
    title_fn: Callable[[int], str] = _read_window_title,
    path_fn: Callable[[int], str] = read_explorer_path,
) -> tuple[bool, str, str]:
    deadline = time.monotonic() + timeout_s
    last_title = ""
    last_path = ""
    while True:
        last_title = title_fn(hwnd)
        if explorer_matches_folder(last_title, "", target_path, label):
            cur = path_fn(hwnd)
            return True, last_title, cur or str(target_path or "")
        last_path = path_fn(hwnd)
        if explorer_matches_folder(last_title, last_path, target_path, label):
            return True, last_title, last_path or str(target_path or "")
        if time.monotonic() >= deadline:
            return False, last_title, last_path
        time.sleep(0.05)


def navigate_explorer(
    target: str,
    *,
    allow_new_window: bool = False,
    prefer_sidebar: bool = True,
    wait_s: float = 1.2,
    list_windows_fn: Callable[[], list[dict[str, Any]]] | None = None,
    focus_fn: Callable[[int], bool] | None = None,
    invoke_fn: Callable[..., dict[str, Any] | None] | None = None,
    title_fn: Callable[[int], str] | None = None,
    path_fn: Callable[[int], str] | None = None,
    startfile_fn: Callable[[str], None] | None = None,
    backend_factory: Callable[[], Any] | None = None,
) -> ExplorerNavResult:
    """Navigate an existing File Explorer window to `target` cleanly, avoiding duplicate windows."""
    resolved_path, label = resolve_known_folder(target)
    if resolved_path is None:
        return ExplorerNavResult(
            ok=False,
            verified=False,
            method="none",
            reused_window=False,
            already_open=False,
            reason=f"could not resolve folder {target!r}",
        )

    focus = focus_fn or focus_window
    get_title = title_fn or _read_window_title
    get_path = path_fn or read_explorer_path
    invoke = invoke_fn or invoke_uia_element
    wins = find_explorer_windows(list_windows_fn)

    # 1. Reuse already-matching Explorer window without duplicate launch or clicks.
    if wins and not allow_new_window:
        for w in wins:
            hwnd = int(w["hwnd"])
            cur_title = str(w.get("title") or get_title(hwnd))
            cur_path = str(w.get("path") or "") or get_path(hwnd)
            if explorer_matches_folder(cur_title, cur_path, resolved_path, label):
                focus(hwnd)
                return ExplorerNavResult(
                    ok=True,
                    verified=True,
                    method="already_at_folder",
                    reused_window=True,
                    already_open=True,
                    hwnd=hwnd,
                    path=cur_path or str(resolved_path),
                    title=cur_title,
                    reason=f"File Explorer already open at {label}",
                )

    # 2. Navigate primary existing Explorer window via UIA sidebar -> click -> Ctrl+L fallback.
    if wins and not allow_new_window:
        hwnd = int(wins[0]["hwnd"])
        focus(hwnd)
        time.sleep(0.06)
        retries = 0
        backend = None

        if prefer_sidebar:
            hit = invoke(
                hwnd,
                title=label,
                roles={"AXOutlineRow", "AXListItem", "AXButton", "AXLink"},
                prefer_left_pane=True,
            )
            if hit is not None:
                ok_nav, new_title, new_path = _poll_explorer_location(
                    hwnd, resolved_path, label, timeout_s=min(0.65, wait_s), title_fn=get_title, path_fn=get_path
                )
                if ok_nav:
                    return ExplorerNavResult(
                        ok=True,
                        verified=True,
                        method=str(hit.get("method") or "uia_sidebar_select"),
                        reused_window=True,
                        already_open=False,
                        hwnd=hwnd,
                        path=new_path or str(resolved_path),
                        title=new_title,
                        reason=f"Navigated via Explorer sidebar ({hit.get('method', 'uia')})",
                    )
                # Pattern returned False or didn't switch (e.g. TreeView needs physical click) -> click verified rect.
                w_el, h_el = float(hit.get("w", 0.0)), float(hit.get("h", 0.0))
                if w_el > 2 and h_el > 2:
                    retries += 1
                    if backend is None:
                        if backend_factory is not None:
                            backend = backend_factory()
                        else:
                            from .windows import WindowsBackend

                            backend = WindowsBackend()
                    cx = float(hit["x"]) + w_el / 2.0
                    cy = float(hit["y"]) + h_el / 2.0
                    _click_point(backend, cx, cy)
                    ok_nav, new_title, new_path = _poll_explorer_location(
                        hwnd, resolved_path, label, timeout_s=min(0.75, wait_s), title_fn=get_title, path_fn=get_path
                    )
                    if ok_nav:
                        return ExplorerNavResult(
                            ok=True,
                            verified=True,
                            method="uia_sidebar_click",
                            reused_window=True,
                            already_open=False,
                            hwnd=hwnd,
                            path=new_path or str(resolved_path),
                            title=new_title,
                            reason=f"Clicked sidebar item '{label}' and verified folder",
                            retries=retries,
                        )

        # Ctrl+L address bar fallback (reliable for any folder path or collapsed sidebar).
        retries += 1
        if backend is None:
            if backend_factory is not None:
                backend = backend_factory()
            else:
                from .windows import WindowsBackend

                backend = WindowsBackend()
        _send_ctrl_l_and_path(backend, str(resolved_path))
        ok_nav, new_title, new_path = _poll_explorer_location(
            hwnd, resolved_path, label, timeout_s=wait_s, title_fn=get_title, path_fn=get_path
        )
        if ok_nav:
            return ExplorerNavResult(
                ok=True,
                verified=True,
                method="address_bar",
                reused_window=True,
                already_open=False,
                hwnd=hwnd,
                path=new_path or str(resolved_path),
                title=new_title,
                reason=f"Navigated via Explorer address bar to {resolved_path}",
                retries=retries,
            )

    # 3. No usable Explorer window (or new window requested): launch cleanly.
    launcher = startfile_fn or (os.startfile if hasattr(os, "startfile") else None)
    if launcher is None:
        return ExplorerNavResult(
            ok=False,
            verified=False,
            method="startfile",
            reused_window=False,
            already_open=False,
            path=str(resolved_path),
            reason="startfile unavailable on this platform",
        )
    before_hwnds = {int(w["hwnd"]) for w in find_explorer_windows(list_windows_fn)}
    launcher(str(resolved_path))
    deadline = time.monotonic() + max(1.4, wait_s)
    while time.monotonic() < deadline:
        after_wins = find_explorer_windows(list_windows_fn)
        for w in after_wins:
            hwnd = int(w["hwnd"])
            cur_title = str(w.get("title") or get_title(hwnd))
            cur_path = str(w.get("path") or "") or get_path(hwnd)
            if (hwnd not in before_hwnds) or explorer_matches_folder(cur_title, cur_path, resolved_path, label):
                if explorer_matches_folder(cur_title, cur_path, resolved_path, label):
                    return ExplorerNavResult(
                        ok=True,
                        verified=True,
                        method="startfile",
                        reused_window=False,
                        already_open=False,
                        hwnd=hwnd,
                        path=cur_path or str(resolved_path),
                        title=cur_title,
                        reason=f"Opened {resolved_path} in File Explorer",
                    )
        time.sleep(0.05)

    return ExplorerNavResult(
        ok=False,
        verified=False,
        method="startfile",
        reused_window=False,
        already_open=False,
        path=str(resolved_path),
        reason=f"File Explorer did not confirm navigation to {resolved_path}",
    )


def verify_file_exists(folder: str | Path, filename: str, *, expected_text: str | None = None) -> tuple[bool, str]:
    """Verify file creation (and optional content substring) inside `folder`."""
    base, _ = resolve_known_folder(str(folder)) if isinstance(folder, str) and folder.lower() in _FOLDER_SYNONYMS else (Path(folder), "")
    target_dir = base if base is not None else Path(folder)
    candidate = Path(filename) if Path(filename).is_absolute() else target_dir / filename
    if not candidate.is_file():
        return False, f"file does not exist: {candidate}"
    if expected_text is not None:
        try:
            content = candidate.read_text(encoding="utf-8", errors="replace")
        except Exception as exc:
            return False, f"could not read {candidate}: {exc}"
        if expected_text not in content:
            return False, f"file {candidate.name} exists ({len(content)} chars) but expected text not found"
    return True, f"verified file {candidate}"
