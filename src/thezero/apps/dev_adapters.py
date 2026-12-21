"""Development & Text Application Adapters: VS Code, Windows Terminal, and Notepad."""

from __future__ import annotations

import re
import shutil
import subprocess
from pathlib import Path
from typing import Any

from ..act import app_launch, windows_layout
from .base import (
    AppActionResult,
    AppAdapter,
    AppCapability,
    AppIdentity,
    AppState,
    ensure_safe_home_path,
)

_DESTRUCTIVE_CMD_RE = re.compile(
    r"(?:\brm\s+-[a-z]*r[a-z]*f|\brmdir\s+/s|\brd\s+/s|\bdel\s+/[sqf]|\bformat\s+[a-z]:|"
    r"\bremove-item\b[^\n]*-recurse|\breg\s+delete\b|\bshutdown\b|\brestart-computer\b|"
    r"\bdiskpart\b|\bbcdedit\b|\bgit\s+push\s+--force|\bgit\s+reset\s+--hard)",
    re.I,
)


def _parse_vscode_workspace(title: str) -> tuple[str, str]:
    """Return `(active_file, workspace_name)` from a VS Code window title."""
    parts = [p.strip() for p in (title or "").split(" - ") if p.strip()]
    if parts and parts[-1].lower() == "visual studio code":
        parts = parts[:-1]
    if len(parts) >= 2:
        return parts[0].lstrip("● ").strip(), parts[-1]
    if len(parts) == 1:
        return "", parts[0]
    return "", ""


class VSCodeAdapter(AppAdapter):
    """VS Code integration: workspace/file operations via CLI & filesystem + UIA/shortcut editing."""

    app_id = "vscode"
    display_name = "Visual Studio Code"

    def __init__(self) -> None:
        self._bin = shutil.which("code") or ""

    def capability(self) -> AppCapability:
        avail = bool(self._bin)
        return AppCapability(
            app_id=self.app_id,
            display_name=self.display_name,
            adapter_available=avail,
            supported_operations=(
                "inspect_workspace",
                "list_files",
                "create_file",
                "read_file",
                "edit_file",
                "open_file",
                "open_terminal",
                "switch_tab",
                "save",
            ),
            preferred_method="filesystem",
            connection_state="available" if avail else "unavailable",
            verification_support=True,
            known_limitations=(
                "File reads/writes are scoped to the user's home directory and block sensitive files.",
                "Reading live inline diagnostics requires a VS Code extension or language server CLI.",
            ),
        )

    def inspect_state(self, identity: AppIdentity | None = None) -> AppState:
        title = identity.window_title if identity else ""
        active_file, workspace = _parse_vscode_workspace(title)
        return AppState(
            app_id=self.app_id,
            hwnd=identity.hwnd if identity else 0,
            window_title=title,
            active_document=active_file,
            connection_state="connected" if (identity and identity.hwnd) else ("available" if self._bin else "unavailable"),
            extra={"workspace": workspace, "cli_path": self._bin},
        )

    def execute(
        self,
        operation: str,
        params: dict[str, Any] | None = None,
        identity: AppIdentity | None = None,
    ) -> AppActionResult:
        p = params or {}
        op = (operation or "").strip().lower()
        base = Path(p["base_dir"]) if p.get("base_dir") else None
        hwnd = int(p.get("hwnd") or (identity.hwnd if identity else 0) or 0)
        try:
            if op == "inspect_workspace":
                st = self.inspect_state(identity)
                return AppActionResult(ok=True, verified=bool(st.extra.get("workspace") or st.active_document), app_id=self.app_id, operation=op, method="uia", data={"active_file": st.active_document, **st.extra})
            if op == "list_files":
                ws = ensure_safe_home_path(p.get("workspace") or p.get("path") or ".", base_dir=base)
                if not ws.is_dir():
                    return AppActionResult(ok=False, verified=False, app_id=self.app_id, operation=op, method="filesystem", error=f"workspace not found: {ws}")
                files = [
                    str(f.relative_to(ws))
                    for f in sorted(ws.rglob("*"))
                    if f.is_file() and ".git" not in f.parts and "node_modules" not in f.parts
                ][:100]
                return AppActionResult(ok=True, verified=True, app_id=self.app_id, operation=op, method="filesystem", data={"workspace": str(ws), "files": files, "count": len(files)})
            if op == "create_file":
                target = ensure_safe_home_path(p.get("path") or "", base_dir=base)
                if target.exists() and not p.get("confirm"):
                    return AppActionResult(ok=False, verified=False, app_id=self.app_id, operation=op, method="filesystem", error=f"file exists: {target.name}; pass confirm=True to overwrite")
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_text(str(p.get("content") or ""), encoding="utf-8")
                if p.get("open_in_editor") and self._bin:
                    subprocess.Popen([self._bin, str(target)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                ok = target.is_file()
                return AppActionResult(ok=ok, verified=ok, app_id=self.app_id, operation=op, method="filesystem", data={"path": str(target), "size": target.stat().st_size if ok else 0})
            if op == "read_file":
                target = ensure_safe_home_path(p.get("path") or "", base_dir=base)
                if not target.is_file():
                    return AppActionResult(ok=False, verified=False, app_id=self.app_id, operation=op, method="filesystem", error=f"file not found: {target.name}")
                text = target.read_text(encoding="utf-8", errors="replace")[:32000]
                return AppActionResult(ok=True, verified=True, app_id=self.app_id, operation=op, method="filesystem", data={"path": str(target), "content": text, "length": len(text)})
            if op == "edit_file":
                target = ensure_safe_home_path(p.get("path") or "", base_dir=base)
                if not target.is_file():
                    return AppActionResult(ok=False, verified=False, app_id=self.app_id, operation=op, method="filesystem", error=f"file not found: {target.name}")
                content = target.read_text(encoding="utf-8", errors="replace")
                if "find" in p and "replace" in p:
                    old, new = str(p["find"]), str(p["replace"])
                    if old not in content:
                        return AppActionResult(ok=False, verified=False, app_id=self.app_id, operation=op, method="filesystem", error=f"text not found: {old!r}")
                    updated = content.replace(old, new, int(p.get("count", 1)))
                elif "append" in p:
                    updated = content + str(p["append"])
                else:
                    updated = str(p.get("content") or "")
                target.write_text(updated, encoding="utf-8")
                verify_txt = target.read_text(encoding="utf-8", errors="replace")
                ok = verify_txt == updated
                return AppActionResult(ok=ok, verified=ok, app_id=self.app_id, operation=op, method="filesystem", data={"path": str(target), "length": len(verify_txt)})
            if op == "open_file":
                target = ensure_safe_home_path(p.get("path") or "", base_dir=base)
                if not self._bin:
                    return AppActionResult(ok=False, verified=False, app_id=self.app_id, operation=op, method="none", error="VS Code CLI ('code') not found in PATH")
                subprocess.Popen([self._bin, str(target)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                return AppActionResult(ok=True, verified=False, app_id=self.app_id, operation=op, method="api", data={"path": str(target)})
            if op == "open_terminal":
                if hwnd:
                    windows_layout.focus_window(hwnd)
                windows_layout.send_key("ctrl", "`")
                return AppActionResult(ok=True, verified=False, app_id=self.app_id, operation=op, method="shortcut")
            if op == "switch_tab":
                if hwnd:
                    windows_layout.focus_window(hwnd)
                windows_layout.send_key("ctrl", "tab")
                return AppActionResult(ok=True, verified=False, app_id=self.app_id, operation=op, method="shortcut")
            if op == "save":
                if hwnd:
                    windows_layout.focus_window(hwnd)
                windows_layout.send_key("ctrl", "s")
                return AppActionResult(ok=True, verified=False, app_id=self.app_id, operation=op, method="shortcut")
            return AppActionResult(ok=False, verified=False, app_id=self.app_id, operation=op, method="none", error=f"unsupported vscode operation {op!r}")
        except Exception as exc:
            return AppActionResult(ok=False, verified=False, app_id=self.app_id, operation=op, method="none", error=str(exc))


class TerminalAdapter(AppAdapter):
    """Safeguarded Windows Terminal / PowerShell adapter."""

    app_id = "terminal"
    display_name = "Windows Terminal"

    def __init__(self) -> None:
        self._wt = shutil.which("wt") or ""
        self._ps = shutil.which("powershell") or shutil.which("pwsh") or ""

    def capability(self) -> AppCapability:
        avail = bool(self._ps or self._wt)
        return AppCapability(
            app_id=self.app_id,
            display_name=self.display_name,
            adapter_available=avail,
            supported_operations=("run_command", "new_tab", "inspect_terminal"),
            preferred_method="api",
            required_permissions=("Standard user (elevation required only for admin commands)",),
            connection_state="available" if avail else "unavailable",
            verification_support=True,
            known_limitations=(
                "Destructive shell commands are blocked unless confirmed=True.",
                "Commands run in a bounded subprocess with timeout (max 30s) to preserve UI responsiveness.",
            ),
        )

    def execute(
        self,
        operation: str,
        params: dict[str, Any] | None = None,
        identity: AppIdentity | None = None,
    ) -> AppActionResult:
        p = params or {}
        op = (operation or "").strip().lower()
        try:
            if op == "inspect_terminal":
                return AppActionResult(
                    ok=True,
                    verified=True,
                    app_id=self.app_id,
                    operation=op,
                    method="api",
                    data={"wt_path": self._wt, "powershell_path": self._ps, "hwnd": identity.hwnd if identity else 0},
                )
            if op == "new_tab":
                if not self._wt:
                    return AppActionResult(ok=False, verified=False, app_id=self.app_id, operation=op, method="none", error="Windows Terminal (wt.exe) not found")
                profile = str(p.get("profile") or "").strip()
                cmd = [self._wt, "-w", "0", "new-tab"] + (["-p", profile] if profile else [])
                subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                return AppActionResult(ok=True, verified=False, app_id=self.app_id, operation=op, method="api", data={"profile": profile})
            if op == "run_command":
                command = str(p.get("command") or "").strip()
                if not command:
                    return AppActionResult(ok=False, verified=False, app_id=self.app_id, operation=op, method="none", error="empty command")
                if _DESTRUCTIVE_CMD_RE.search(command) and not p.get("confirmed"):
                    return AppActionResult(
                        ok=False,
                        verified=False,
                        app_id=self.app_id,
                        operation=op,
                        method="none",
                        error=f"blocked potentially destructive command; confirm before running: {command[:80]}",
                        recovery_hint="Ask user for explicit confirmation, then retry with confirmed=True.",
                    )
                if not self._ps:
                    return AppActionResult(ok=False, verified=False, app_id=self.app_id, operation=op, method="none", error="PowerShell not found")
                timeout_s = min(30.0, max(1.0, float(p.get("timeout_s") or 10.0)))
                cwd = str(ensure_safe_home_path(p["cwd"])) if p.get("cwd") else None
                proc = subprocess.run(
                    [self._ps, "-NoProfile", "-Command", command],
                    capture_output=True,
                    text=True,
                    timeout=timeout_s,
                    cwd=cwd,
                )
                ok = proc.returncode == 0
                return AppActionResult(
                    ok=ok,
                    verified=True,
                    app_id=self.app_id,
                    operation=op,
                    method="api",
                    data={
                        "returncode": proc.returncode,
                        "stdout": (proc.stdout or "").strip()[:8000],
                        "stderr": (proc.stderr or "").strip()[:2000],
                    },
                    error="" if ok else (proc.stderr or f"command exited {proc.returncode}").strip()[:300],
                )
            return AppActionResult(ok=False, verified=False, app_id=self.app_id, operation=op, method="none", error=f"unsupported terminal operation {op!r}")
        except subprocess.TimeoutExpired:
            return AppActionResult(ok=False, verified=False, app_id=self.app_id, operation=op, method="api", error="command timed out")
        except Exception as exc:
            return AppActionResult(ok=False, verified=False, app_id=self.app_id, operation=op, method="none", error=str(exc))


class NotepadAdapter(AppAdapter):
    """Notepad adapter combining safe file I/O with `app_launch.type_into_app`."""

    app_id = "notepad"
    display_name = "Notepad"

    def capability(self) -> AppCapability:
        avail = bool(shutil.which("notepad"))
        return AppCapability(
            app_id=self.app_id,
            display_name=self.display_name,
            adapter_available=avail,
            supported_operations=("type_text", "create_document", "read_document", "replace_text"),
            preferred_method="filesystem",
            connection_state="available" if avail else "unavailable",
            verification_support=True,
            known_limitations=("File operations are scoped to the user's home directory.",),
        )

    def execute(
        self,
        operation: str,
        params: dict[str, Any] | None = None,
        identity: AppIdentity | None = None,
    ) -> AppActionResult:
        p = params or {}
        op = (operation or "").strip().lower()
        base = Path(p["base_dir"]) if p.get("base_dir") else None
        try:
            if op == "type_text":
                text = str(p.get("text") or "")
                res = app_launch.type_into_app("notepad", text)
                ok = res.get("status") in {"typed", "ok"}
                return AppActionResult(ok=ok, verified=ok, app_id=self.app_id, operation=op, method="uia", data=res, error="" if ok else str(res.get("error") or "notepad typing failed"))
            if op == "create_document":
                target = ensure_safe_home_path(p.get("path") or "", base_dir=base)
                if target.exists() and not p.get("confirm"):
                    return AppActionResult(ok=False, verified=False, app_id=self.app_id, operation=op, method="filesystem", error=f"file exists: {target.name}; pass confirm=True to overwrite")
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_text(str(p.get("content") or ""), encoding="utf-8")
                ok = target.is_file()
                return AppActionResult(ok=ok, verified=ok, app_id=self.app_id, operation=op, method="filesystem", data={"path": str(target), "length": len(str(p.get("content") or ""))})
            if op == "read_document":
                target = ensure_safe_home_path(p.get("path") or "", base_dir=base)
                if not target.is_file():
                    return AppActionResult(ok=False, verified=False, app_id=self.app_id, operation=op, method="filesystem", error=f"file not found: {target.name}")
                content = target.read_text(encoding="utf-8", errors="replace")[:32000]
                return AppActionResult(ok=True, verified=True, app_id=self.app_id, operation=op, method="filesystem", data={"path": str(target), "content": content})
            if op == "replace_text":
                target = ensure_safe_home_path(p.get("path") or "", base_dir=base)
                if not target.is_file():
                    return AppActionResult(ok=False, verified=False, app_id=self.app_id, operation=op, method="filesystem", error=f"file not found: {target.name}")
                content = target.read_text(encoding="utf-8", errors="replace")
                old, new = str(p.get("find") or ""), str(p.get("replace") or "")
                if not old or old not in content:
                    return AppActionResult(ok=False, verified=False, app_id=self.app_id, operation=op, method="filesystem", error=f"text not found: {old!r}")
                updated = content.replace(old, new)
                target.write_text(updated, encoding="utf-8")
                ok = target.read_text(encoding="utf-8", errors="replace") == updated
                return AppActionResult(ok=ok, verified=ok, app_id=self.app_id, operation=op, method="filesystem", data={"path": str(target), "replacements": content.count(old)})
            return AppActionResult(ok=False, verified=False, app_id=self.app_id, operation=op, method="none", error=f"unsupported notepad operation {op!r}")
        except Exception as exc:
            return AppActionResult(ok=False, verified=False, app_id=self.app_id, operation=op, method="none", error=str(exc))
