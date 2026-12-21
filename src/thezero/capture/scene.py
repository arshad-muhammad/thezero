"""Incremental desktop SceneState tracking and fast post-action verification."""

from __future__ import annotations

import hashlib
import json
import sys
import time
from dataclasses import dataclass, field
from io import BytesIO
from pathlib import Path
from typing import Any

from PIL import Image, ImageChops

from ..commands import Command
from ..elements import ElementTable, parse_table
from ..types import Frame


@dataclass(frozen=True)
class SceneSnapshot:
    hwnd: int = 0
    pid: int = 0
    app_name: str = ""
    window_title: str = ""
    window_class: str = ""
    current_path: str = ""
    focused_role: str = ""
    focused_name: str = ""
    dialog_title: str = ""
    dialog_buttons: tuple[str, ...] = ()
    element_count: int = 0
    elements_hash: str = ""
    frame_seq: int = 0
    frame_t: float = 0.0
    changed_rect: tuple[int, int, int, int] | None = None
    uia_ms: float = 0.0
    capture_ms: float = 0.0
    ocr_ms: float = 0.0

    def summary(self) -> str:
        parts: list[str] = []
        if self.app_name:
            parts.append(f"app={self.app_name}")
        if self.window_title and self.window_title != self.app_name:
            parts.append(f"window={self.window_title[:60]!r}")
        if self.current_path:
            parts.append(f"path={self.current_path[:70]!r}")
        if self.dialog_title:
            parts.append(f"dialog={self.dialog_title[:50]!r}")
        if self.focused_name or self.focused_role:
            focus = f"{self.focused_role} {self.focused_name[:40]!r}".strip()
            parts.append(f"focus={focus}")
        joined = " | ".join(parts)
        if joined:
            try:
                from ..memory_store import scan_untrusted_text

                return scan_untrusted_text(joined)
            except Exception:
                return joined
        return joined


@dataclass(frozen=True)
class SceneDelta:
    previous: SceneSnapshot | None
    current: SceneSnapshot
    app_changed: bool = False
    title_changed: bool = False
    focus_changed: bool = False
    dialog_opened: bool = False
    elements_changed: bool = False
    screen_changed: bool = False

    @property
    def meaningful(self) -> bool:
        return (
            self.app_changed
            or self.title_changed
            or self.focus_changed
            or self.dialog_opened
            or self.elements_changed
            or self.screen_changed
        )


def _win32_foreground_info() -> tuple[int, int, str, str]:
    """Return `(hwnd, pid, app_name, window_title)` on Windows, or empty defaults."""
    hwnd, pid, exe, title, _cls = _win32_foreground_details()
    return hwnd, pid, exe, title


def _win32_foreground_details() -> tuple[int, int, str, str, str]:
    """Return `(hwnd, pid, app_name, window_title, window_class)` on Windows."""
    if sys.platform != "win32":
        return 0, 0, "", "", ""
    import ctypes
    from ctypes import wintypes

    user32 = ctypes.windll.user32
    kernel32 = ctypes.windll.kernel32
    hwnd = int(user32.GetForegroundWindow() or 0)
    if not hwnd:
        return 0, 0, "", "", ""
    pid_val = wintypes.DWORD(0)
    user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid_val))
    pid = int(pid_val.value)
    exe = ""
    if pid:
        h = kernel32.OpenProcess(0x1000, False, pid)
        if h:
            try:
                buf = ctypes.create_unicode_buffer(512)
                sz = wintypes.DWORD(len(buf))
                if kernel32.QueryFullProcessImageNameW(h, 0, buf, ctypes.byref(sz)):
                    exe = Path(buf.value).name
            finally:
                kernel32.CloseHandle(handle_to_close := h)
                _ = handle_to_close
    title = ""
    n = int(user32.GetWindowTextLengthW(hwnd) or 0)
    if n > 0:
        tbuf = ctypes.create_unicode_buffer(n + 1)
        user32.GetWindowTextW(hwnd, tbuf, n + 1)
        title = tbuf.value.strip()
    cls_buf = ctypes.create_unicode_buffer(128)
    cls_len = int(user32.GetClassNameW(hwnd, cls_buf, len(cls_buf)) or 0)
    cls_name = cls_buf.value[:cls_len].strip() if cls_len > 0 else ""
    return hwnd, pid, exe, title, cls_name


def _infer_explorer_path(window_title: str, elements: list[dict[str, Any]]) -> str:
    """Infer filesystem folder path from Explorer UIA elements or title."""
    for item in elements:
        aid = str(item.get("id") or "")
        ttl = str(item.get("title") or "")
        val = str(item.get("value") or "")
        if "address" in aid.lower() or ttl.lower().startswith("address:"):
            cand = val or ttl.split(":", 1)[-1].strip()
            if cand and (":" in cand or cand.startswith("\\\\")):
                return cand
        if ttl.lower() in {"downloads", "pictures", "documents", "desktop", "music", "videos"} and (
            item.get("selected") or ttl.lower() == window_title.split(" - ")[0].strip().lower()
        ):
            p = Path.home() / ttl
            if p.exists():
                return str(p)
    lead = window_title.split(" - File Explorer")[0].strip()
    known = {
        "downloads": Path.home() / "Downloads",
        "pictures": Path.home() / "Pictures",
        "documents": Path.home() / "Documents",
        "desktop": Path.home() / "Desktop",
        "music": Path.home() / "Music",
        "videos": Path.home() / "Videos",
    }
    if lead.lower() in known:
        return str(known[lead.lower()])
    if (":" in lead or lead.startswith("\\\\")) and Path(lead).exists():
        return lead
    return ""


@dataclass
class SceneTracker:
    """Maintains incremental `SceneSnapshot` and `ElementTable` across frames and actions."""

    last: SceneSnapshot | None = None
    last_table: ElementTable | None = None
    _table_seq: int = 0
    _raw_elements: list[dict[str, Any]] = field(default_factory=list)

    def observe(
        self,
        frame: Frame | None,
        *,
        elements: list[dict[str, Any]] | None = None,
        refresh_uia: bool = False,
        uia_budget_s: float = 0.22,
    ) -> SceneDelta:
        hwnd, pid, app_name, title, wclass = _win32_foreground_details()
        prev = self.last
        seq = frame.seq if frame is not None else (prev.frame_seq if prev else 0)
        uia_ms = 0.0

        raw_els = elements
        if raw_els is None and refresh_uia and sys.platform == "win32" and frame is not None:
            t0 = time.perf_counter()
            try:
                from ..act.windows_uia import foreground_elements

                raw_els = foreground_elements(
                    frame_width=frame.width,
                    frame_height=frame.height,
                    max_elements=150,
                    max_nodes=800,
                    max_depth=14,
                    time_budget_s=uia_budget_s,
                )
            except Exception:
                raw_els = []
            uia_ms = round((time.perf_counter() - t0) * 1000.0, 2)
        if raw_els is not None:
            self._raw_elements = raw_els
            if frame is not None:
                self._table_seq += 1
                numbered = []
                for idx, item in enumerate(raw_els, 1):
                    numbered.append(
                        {
                            "n": idx,
                            "role": item.get("role", "AXElement"),
                            "x": int(round(item.get("x", 0))),
                            "y": int(round(item.get("y", 0))),
                            "w": max(1, int(round(item.get("w", 1)))),
                            "h": max(1, int(round(item.get("h", 1)))),
                            **({"title": item["title"]} if item.get("title") else {}),
                            **({"id": item["id"]} if item.get("id") else {}),
                            **({"value": item["value"]} if item.get("value") else {}),
                            **({"enabled": False} if item.get("enabled") is False else {}),
                            **({"layer": "dialog"} if item.get("layer") == "dialog" else {}),
                        }
                    )
                try:
                    self.last_table = parse_table(
                        {
                            "table": f"win_{self._table_seq}",
                            "frame_seq": seq,
                            "frame": [frame.width, frame.height],
                            "elements": numbered,
                        }
                    )
                except Exception:
                    pass

        focused_role = ""
        focused_name = ""
        dialog_title = ""
        dialog_buttons: list[str] = []
        for item in self._raw_elements:
            if item.get("focused") and not focused_name:
                focused_role = str(item.get("role", ""))
                focused_name = str(item.get("title") or item.get("id") or "")
            if item.get("role") == "AXDialog" and item.get("title") and not dialog_title:
                dialog_title = str(item["title"])
            if item.get("layer") == "dialog" and item.get("role") == "AXButton" and item.get("title"):
                dialog_buttons.append(str(item["title"]))

        cur_path = ""
        if app_name.lower() == "explorer.exe" or wclass in {"CabinetWClass", "ExploreWClass"}:
            cur_path = _infer_explorer_path(title, self._raw_elements)

        el_hash = ""
        if self._raw_elements:
            digest = hashlib.blake2b(
                json.dumps(self._raw_elements, sort_keys=True, separators=(",", ":")).encode("utf-8"),
                digest_size=8,
            ).hexdigest()
            el_hash = digest

        rect_meta = frame.meta.get("changed_rect") if frame is not None else None
        rect = (
            (int(rect_meta[0]), int(rect_meta[1]), int(rect_meta[2]), int(rect_meta[3]))
            if isinstance(rect_meta, (list, tuple)) and len(rect_meta) == 4
            else None
        )
        cap_ms = float(frame.meta.get("capture_ms", 0.0) or 0.0) if frame is not None else 0.0
        cur = SceneSnapshot(
            hwnd=hwnd,
            pid=pid,
            app_name=app_name,
            window_title=title,
            window_class=wclass,
            current_path=cur_path,
            focused_role=focused_role,
            focused_name=focused_name,
            dialog_title=dialog_title,
            dialog_buttons=tuple(dialog_buttons[:8]),
            element_count=len(self._raw_elements),
            elements_hash=el_hash,
            frame_seq=seq,
            frame_t=frame.t if frame is not None else 0.0,
            changed_rect=rect,
            uia_ms=uia_ms or (prev.uia_ms if prev and raw_els is None else 0.0),
            capture_ms=cap_ms,
        )
        self.last = cur
        if prev is None:
            return SceneDelta(
                previous=None,
                current=cur,
                app_changed=bool(cur.app_name),
                title_changed=bool(cur.window_title),
                focus_changed=bool(cur.focused_name),
                dialog_opened=bool(cur.dialog_title),
                elements_changed=bool(cur.elements_hash),
                screen_changed=frame is not None,
            )
        return SceneDelta(
            previous=prev,
            current=cur,
            app_changed=(cur.hwnd != prev.hwnd or cur.app_name != prev.app_name),
            title_changed=(cur.window_title != prev.window_title),
            focus_changed=(cur.focused_name != prev.focused_name or cur.focused_role != prev.focused_role),
            dialog_opened=(bool(cur.dialog_title) and cur.dialog_title != prev.dialog_title),
            elements_changed=(cur.elements_hash != prev.elements_hash),
            screen_changed=(frame is not None and bool(frame.changed) and frame.seq != prev.frame_seq),
        )


def _patch_changed(before: Frame | None, after: Frame | None, x: int, y: int, radius: int = 24) -> bool:
    if before is None or after is None or (before.width, before.height) != (after.width, after.height):
        return False
    try:
        with Image.open(BytesIO(before.jpeg)) as ia, Image.open(BytesIO(after.jpeg)) as ib:
            box = (
                max(0, x - radius),
                max(0, y - radius),
                min(ia.width, x + radius),
                min(ia.height, y + radius),
            )
            if box[2] <= box[0] or box[3] <= box[1]:
                return False
            pa = ia.convert("L").crop(box)
            pb = ib.convert("L").crop(box)
            diff = ImageChops.difference(pa, pb)
            hist = diff.histogram()
            # Count pixels differing by > 16 gray levels.
            changed = sum(hist[17:])
            return changed >= 8
    except Exception:
        return False


def verify_action_effect(
    before: SceneSnapshot,
    after: SceneSnapshot,
    cmd: Command,
    *,
    ring_changes_before: int = 0,
    ring_changes_after: int = 0,
    before_frame: Frame | None = None,
    after_frame: Frame | None = None,
    expected_folder: str = "",
    expected_app: str = "",
    expected_path_exists: str | Path | None = None,
) -> tuple[bool, str]:
    """Verify post-action outcomes semantically (folder, app, Chrome profile, file, UI delta)."""
    if expected_path_exists is not None:
        p = Path(expected_path_exists)
        if not p.exists():
            return False, f"expected file/folder not found on disk: {p.name}"
        return True, f"verified path exists: {p.name}"

    if expected_folder:
        want = expected_folder.strip().lower().rstrip("\\/")
        want_leaf = Path(expected_folder).name.lower() if expected_folder else want
        path_low = after.current_path.lower().rstrip("\\/")
        title_low = after.window_title.lower()
        if path_low == want or (want_leaf and (path_low.endswith(want_leaf) or title_low.startswith(want_leaf))):
            return True, f"folder active: {after.current_path or after.window_title}"
        return False, f"active window ({after.current_path or after.window_title!r}) did not navigate to {expected_folder!r}"

    if expected_app:
        low_app = expected_app.strip().lower()
        if low_app == "chrome" and "who's using chrome" in after.window_title.lower():
            return False, "Chrome opened on profile chooser ('Who's using Chrome?')"
        if low_app in after.app_name.lower() or low_app in after.window_title.lower():
            return True, f"{after.app_name or after.window_title} is active"

    if cmd.verb == "open":
        target = str(cmd.args.get("text") or cmd.args.get("target") or "").strip()
        low_t = target.lower()
        if "chrome" in low_t and "who's using chrome" in after.window_title.lower():
            return True, "Chrome profile chooser visible"
        if low_t in {"downloads", "pictures", "documents", "desktop", "music", "videos"}:
            if low_t in after.current_path.lower() or low_t in after.window_title.lower():
                return True, f"folder opened: {after.current_path or after.window_title}"
        if (
            after.hwnd != before.hwnd
            or after.app_name != before.app_name
            or after.window_title != before.window_title
            or after.current_path != before.current_path
        ):
            return True, "window/app switched"
        if ring_changes_after > ring_changes_before:
            return True, "screen changed after open"
        return False, f"foreground window did not change after open {target!r}"

    if after.hwnd != before.hwnd or after.app_name != before.app_name:
        return True, f"switched to {after.app_name or after.window_title}"
    if after.dialog_title and after.dialog_title != before.dialog_title:
        return True, f"dialog opened: {after.dialog_title}"
    if after.current_path and after.current_path != before.current_path:
        return True, f"folder changed to {after.current_path}"
    if after.window_title != before.window_title:
        return True, "window title updated"
    if after.focused_name != before.focused_name or after.focused_role != before.focused_role:
        return True, "keyboard focus moved"
    if after.elements_hash and after.elements_hash != before.elements_hash:
        return True, "UI element tree changed"

    if cmd.verb in {"click", "double", "el_press"}:
        px = cmd.args.get("x")
        py = cmd.args.get("y")
        if px is None and isinstance(cmd.args.get("element"), dict):
            el = cmd.args["element"]
            px = int(el["x"] + el["w"] // 2)
            py = int(el["y"] + el["h"] // 2)
        if isinstance(px, int) and isinstance(py, int) and _patch_changed(before_frame, after_frame, px, py):
            return True, "target region pixels changed"

    if ring_changes_after > ring_changes_before:
        return True, "screen frame changed"

    if cmd.verb in {"wait", "move", "say", "note", "inspect", "done"}:
        return True, "non-mutating command"
    return False, f"no observable UI, path, focus, or pixel change after {cmd.verb} on {after.app_name or after.window_title or 'desktop'}"


def process_resource_usage() -> dict[str, float]:
    """Return current process CPU time (s) and RSS/working set (MB) without extra packages."""
    cpu_s = round(time.process_time(), 3)
    if sys.platform != "win32":
        return {"memory_mb": 0.0, "cpu_s": cpu_s}
    try:
        import ctypes
        from ctypes import wintypes

        class PROCESS_MEMORY_COUNTERS(ctypes.Structure):
            _fields_ = [
                ("cb", wintypes.DWORD),
                ("PageFaultCount", wintypes.DWORD),
                ("PeakWorkingSetSize", ctypes.c_size_t),
                ("WorkingSetSize", ctypes.c_size_t),
                ("QuotaPeakPagedPoolUsage", ctypes.c_size_t),
                ("QuotaPagedPoolUsage", ctypes.c_size_t),
                ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t),
                ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
                ("PagefileUsage", ctypes.c_size_t),
                ("PeakPagefileUsage", ctypes.c_size_t),
            ]

        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.GetCurrentProcess.restype = wintypes.HANDLE
        psapi = ctypes.WinDLL("psapi", use_last_error=True)
        psapi.GetProcessMemoryInfo.argtypes = [wintypes.HANDLE, ctypes.POINTER(PROCESS_MEMORY_COUNTERS), wintypes.DWORD]
        psapi.GetProcessMemoryInfo.restype = wintypes.BOOL
        h = kernel32.GetCurrentProcess()
        pmc = PROCESS_MEMORY_COUNTERS()
        pmc.cb = ctypes.sizeof(PROCESS_MEMORY_COUNTERS)
        mem_mb = 0.0
        if psapi.GetProcessMemoryInfo(h, ctypes.byref(pmc), pmc.cb):
            mem_mb = round(pmc.WorkingSetSize / (1024 * 1024), 2)
        return {"memory_mb": mem_mb, "cpu_s": cpu_s}
    except Exception:
        return {"memory_mb": 0.0, "cpu_s": cpu_s}
