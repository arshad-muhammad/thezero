"""Phase 5: Common Application Adapter Framework & Identity Discovery.

Defines the contract every application adapter implements so the task planner
selects the best verified interaction method without hardcoding app logic:
    1. Official application APIs (e.g. Office COM, filesystem APIs)
    2. Supported automation protocols (e.g. CDP loopback)
    3. Accessibility / UI Automation
    4. Application-specific keyboard shortcuts
    5. OCR / visual interaction as last fallback
"""

from __future__ import annotations

import os
import sys
import winreg
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any


def progid_registered(progid: str) -> bool:
    """Return True if a COM ProgID is registered in HKEY_CLASSES_ROOT on Windows."""
    if sys.platform != "win32" or not progid:
        return False
    try:
        key = winreg.OpenKey(winreg.HKEY_CLASSES_ROOT, progid)
        winreg.CloseKey(key)
        return True
    except OSError:
        return False


def file_version(exe_path: str) -> str:
    """Best-effort executable file version lookup on Windows (returns '' if unavailable)."""
    if sys.platform != "win32" or not exe_path or not os.path.isfile(exe_path):
        return ""
    try:
        import ctypes
        from ctypes import wintypes

        ver = ctypes.WinDLL("version", use_last_error=True)
        size = int(ver.GetFileVersionInfoSizeW(exe_path, None) or 0)
        if size <= 0:
            return ""
        buf = ctypes.create_string_buffer(size)
        if not ver.GetFileVersionInfoW(exe_path, 0, size, buf):
            return ""
        ptr = ctypes.c_void_p()
        ln = wintypes.UINT(0)
        if not ver.VerQueryValueW(buf, "\\", ctypes.byref(ptr), ctypes.byref(ln)) or not ptr.value:
            return ""

        class _VS_FIXEDFILEINFO(ctypes.Structure):
            _fields_ = [
                ("dwSignature", wintypes.DWORD),
                ("dwStrucVersion", wintypes.DWORD),
                ("dwFileVersionMS", wintypes.DWORD),
                ("dwFileVersionLS", wintypes.DWORD),
                ("dwProductVersionMS", wintypes.DWORD),
                ("dwProductVersionLS", wintypes.DWORD),
            ]

        info = ctypes.cast(ptr, ctypes.POINTER(_VS_FIXEDFILEINFO)).contents
        ms, ls = int(info.dwFileVersionMS), int(info.dwFileVersionLS)
        return f"{(ms >> 16) & 0xFFFF}.{ms & 0xFFFF}.{(ls >> 16) & 0xFFFF}.{ls & 0xFFFF}"
    except Exception:
        return ""


def process_exe_path(pid: int) -> str:
    if sys.platform != "win32" or not pid:
        return ""
    try:
        import ctypes
        from ctypes import wintypes

        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        h = k32.OpenProcess(0x1000, False, int(pid))
        if not h:
            return ""
        try:
            buf = ctypes.create_unicode_buffer(512)
            sz = wintypes.DWORD(len(buf))
            if k32.QueryFullProcessImageNameW(h, 0, buf, ctypes.byref(sz)):
                return buf.value
        finally:
            k32.CloseHandle(h)
    except Exception:
        pass
    return ""


@dataclass(frozen=True)
class AppIdentity:
    """Normalized runtime identity of a Windows application window or binary."""

    app_id: str
    display_name: str
    exe_name: str = ""
    exe_path: str = ""
    window_title: str = ""
    hwnd: int = 0
    pid: int = 0
    version: str = ""
    browser_kind: str = ""
    automation_interfaces: tuple[str, ...] = ()
    metadata: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class AppCapability:
    """Registry record describing an adapter's verified support & limits."""

    app_id: str
    display_name: str
    adapter_available: bool
    supported_operations: tuple[str, ...]
    preferred_method: str
    required_permissions: tuple[str, ...] = ()
    connection_state: str = "available"  # connected | available | degraded | unavailable
    verification_support: bool = True
    known_limitations: tuple[str, ...] = ()


@dataclass(frozen=True)
class AppState:
    """Point-in-time snapshot of an application's active document, page, or view."""

    app_id: str
    hwnd: int = 0
    window_title: str = ""
    active_document: str = ""
    active_url: str = ""
    controls_count: int = 0
    connection_state: str = "available"
    extra: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class AppActionResult:
    """Structured outcome returned by every adapter operation (never crashes planner)."""

    ok: bool
    verified: bool
    app_id: str
    operation: str
    method: str  # api | protocol | uia | shortcut | filesystem | ocr | none
    data: dict[str, Any] = field(default_factory=dict)
    error: str = ""
    recovery_hint: str = ""


def _guess_app_id(exe_name: str, title: str) -> tuple[str, str, str]:
    """Return `(app_id, display_name, browser_kind)`."""
    e = (exe_name or "").lower()
    t = (title or "").lower()
    if "chrome" in e or "google chrome" in t:
        return "chrome", "Google Chrome", "chrome"
    if "msedge" in e or "microsoft edge" in t:
        return "edge", "Microsoft Edge", "edge"
    if "firefox" in e or "mozilla firefox" in t:
        return "firefox", "Mozilla Firefox", "firefox"
    if "explorer" in e or "file explorer" in t:
        return "explorer", "File Explorer", ""
    if e in {"code.exe", "code.cmd"} or "visual studio code" in t:
        return "vscode", "Visual Studio Code", ""
    if e in {"windowsterminal.exe", "wt.exe", "powershell.exe", "pwsh.exe", "cmd.exe"}:
        return "terminal", "Windows Terminal", ""
    if "notepad" in e or t.endswith(" - notepad"):
        return "notepad", "Notepad", ""
    if "excel" in e or " - excel" in t:
        return "excel", "Microsoft Excel", ""
    if "winword" in e or " - word" in t:
        return "word", "Microsoft Word", ""
    if "powerpnt" in e or " - powerpoint" in t:
        return "powerpoint", "Microsoft PowerPoint", ""
    if "outlook" in e:
        return "outlook", "Microsoft Outlook", ""
    stem = Path(exe_name).stem.lower() if exe_name else "unknown"
    return stem or "unknown", Path(exe_name).stem or "Unknown Application", ""


def identify_window(
    *,
    hwnd: int = 0,
    exe_name: str = "",
    exe_path: str = "",
    title: str = "",
    pid: int = 0,
) -> AppIdentity:
    """Discover application metadata, version, and likely automation interfaces."""
    resolved_path = exe_path or (process_exe_path(pid) if pid else "")
    resolved_exe = exe_name or (Path(resolved_path).name if resolved_path else "")
    app_id, display, browser_kind = _guess_app_id(resolved_exe, title)
    ifaces: list[str] = ["uia"]
    if browser_kind in {"chrome", "edge"}:
        ifaces.insert(0, "cdp")
    elif app_id == "explorer":
        ifaces.insert(0, "filesystem")
    elif app_id in {"vscode", "terminal", "notepad"}:
        ifaces.insert(0, "filesystem")
        if app_id in {"vscode", "terminal"}:
            ifaces.insert(1, "cli")
    elif app_id in {"excel", "word", "powerpoint", "outlook"}:
        progids = {
            "excel": "Excel.Application",
            "word": "Word.Application",
            "powerpoint": "PowerPoint.Application",
            "outlook": "Outlook.Application",
        }
        if progid_registered(progids[app_id]):
            ifaces.insert(0, "com")
    return AppIdentity(
        app_id=app_id,
        display_name=display,
        exe_name=resolved_exe,
        exe_path=resolved_path,
        window_title=title,
        hwnd=int(hwnd or 0),
        pid=int(pid or 0),
        version=file_version(resolved_path) if resolved_path else "",
        browser_kind=browser_kind,
        automation_interfaces=tuple(ifaces),
    )


def ensure_safe_home_path(raw_path: str | Path, *, base_dir: Path | None = None) -> Path:
    """Enforce path containment inside `base_dir` (default: `Path.home()`) and block sensitive dirs."""
    root = (base_dir or Path.home()).resolve()
    p = Path(raw_path).expanduser()
    if not p.is_absolute():
        p = root / p
    resolved = p.resolve()
    if root not in resolved.parents and resolved != root:
        raise PermissionError(f"Path {resolved} is outside allowed root {root}")
    low_parts = {part.lower() for part in resolved.parts}
    if low_parts & {".ssh", ".aws", ".gnupg"} or resolved.name.lower() in {".env", "secrets.json", "keys.json"}:
        raise PermissionError(f"Refused access to sensitive path {resolved.name!r}")
    return resolved


class AppAdapter(ABC):
    """Common interface for all Phase 5 application adapters."""

    app_id: str = ""
    display_name: str = ""

    def matches(self, identity: AppIdentity) -> bool:
        return identity.app_id == self.app_id

    @abstractmethod
    def capability(self) -> AppCapability:
        ...

    def inspect_state(self, identity: AppIdentity | None = None) -> AppState:
        return AppState(
            app_id=self.app_id,
            hwnd=identity.hwnd if identity else 0,
            window_title=identity.window_title if identity else "",
            connection_state=self.capability().connection_state,
        )

    @abstractmethod
    def execute(
        self,
        operation: str,
        params: dict[str, Any] | None = None,
        identity: AppIdentity | None = None,
    ) -> AppActionResult:
        ...

    def verify(
        self,
        operation: str,
        result: AppActionResult,
        identity: AppIdentity | None = None,
    ) -> tuple[bool, str]:
        return result.verified, ("verified" if result.verified else result.error or "unverified")
