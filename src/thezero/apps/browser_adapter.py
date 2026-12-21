"""Browser Adapters (Chrome, Edge, Firefox) reusing `act/chrome.py`, `act/browser_tabs.py`, and `act/browser_results.py`."""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

from ..act import browser_results, browser_tabs, chrome, windows_layout
from .base import AppActionResult, AppAdapter, AppCapability, AppIdentity, AppState

_BROWSER_BINS: dict[str, tuple[str, ...]] = {
    "chrome": (
        r"C:\Program Files\Google\Chrome\Application\chrome.exe",
        r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
    ),
    "edge": (
        r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
        r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
    ),
    "firefox": (r"C:\Program Files\Mozilla Firefox\firefox.exe",),
}

_BOOKMARK_PATHS: dict[str, Path] = {
    "chrome": Path(os.environ.get("LOCALAPPDATA", "")) / "Google" / "Chrome" / "User Data" / "Default" / "Bookmarks",
    "edge": Path(os.environ.get("LOCALAPPDATA", "")) / "Microsoft" / "Edge" / "User Data" / "Default" / "Bookmarks",
}


def find_browser_exe(kind: str) -> str:
    for p in _BROWSER_BINS.get(kind.lower(), ()):
        if os.path.isfile(p):
            return p
    return ""


def _read_chromium_bookmarks(path: Path, query: str = "", limit: int = 30) -> list[dict[str, str]]:
    """Read-only parse of Chromium Bookmarks JSON (never reads Cookies, Login Data, or History passwords)."""
    if not path.is_file():
        return []
    try:
        data = json.loads(path.read_text(encoding="utf-8", errors="replace"))
    except Exception:
        return []
    out: list[dict[str, str]] = []
    q = query.strip().lower()

    def walk(node: Any) -> None:
        if len(out) >= limit or not isinstance(node, dict):
            return
        if node.get("type") == "url":
            name = str(node.get("name") or "")
            url = str(node.get("url") or "")
            if url and (not q or q in name.lower() or q in url.lower()):
                out.append({"name": name, "url": url})
        for child in node.get("children") or []:
            walk(child)

    for root in (data.get("roots") or {}).values():
        walk(root)
    return out


class BrowserAdapter(AppAdapter):
    """Unified adapter for Chrome, Edge, and Firefox delegating to existing `act/browser_*` modules."""

    def __init__(self, kind: str = "chrome") -> None:
        self.app_id = kind.lower()
        self.display_name = {
            "chrome": "Google Chrome",
            "edge": "Microsoft Edge",
            "firefox": "Mozilla Firefox",
        }.get(self.app_id, kind)
        self._exe = find_browser_exe(self.app_id)

    def matches(self, identity: AppIdentity) -> bool:
        return identity.browser_kind == self.app_id or identity.app_id == self.app_id

    def capability(self) -> AppCapability:
        avail = bool(self._exe)
        ops = [
            "list_tabs",
            "switch_tab",
            "new_tab",
            "close_tab",
            "identify_results",
            "open_result",
            "open_url",
            "read_downloads",
            "inspect_page",
        ]
        if self.app_id in {"chrome", "edge"}:
            ops.extend(["pin_tab", "unpin_tab", "mute_tab", "unmute_tab", "read_bookmarks"])
        if self.app_id == "chrome":
            ops.extend(["list_profiles", "select_profile"])
        lims = [
            "Pin/mute/unmute require an open browser window and UIA tab context menu (or CDP on loopback).",
            "Does not read cookies, saved passwords, or private browsing data.",
        ]
        if not avail:
            lims.append(f"{self.display_name} executable not detected in standard install paths.")
        if self.app_id == "firefox":
            lims.append("Chromium bookmark/profile APIs are unavailable on Firefox.")
        return AppCapability(
            app_id=self.app_id,
            display_name=self.display_name,
            adapter_available=avail,
            supported_operations=tuple(ops),
            preferred_method="protocol" if self.app_id in {"chrome", "edge"} else "uia",
            connection_state="available" if avail else "unavailable",
            verification_support=True,
            known_limitations=tuple(lims),
        )

    def inspect_state(self, identity: AppIdentity | None = None) -> AppState:
        hwnd = identity.hwnd if identity else 0
        url = ""
        title = identity.window_title if identity else ""
        tabs_count = 0
        if hwnd:
            try:
                url = browser_tabs.active_tab_url(hwnd) or ""
                tabs_count = len(browser_tabs.list_tabs(hwnd))
            except Exception:
                pass
        return AppState(
            app_id=self.app_id,
            hwnd=hwnd,
            window_title=title,
            active_document=title,
            active_url=url,
            controls_count=tabs_count,
            connection_state="connected" if hwnd else ("available" if self._exe else "unavailable"),
            extra={"exe_path": self._exe, "tab_count": tabs_count},
        )

    def execute(
        self,
        operation: str,
        params: dict[str, Any] | None = None,
        identity: AppIdentity | None = None,
    ) -> AppActionResult:
        p = params or {}
        hwnd = int(p.get("hwnd") or (identity.hwnd if identity else 0) or 0)
        op = (operation or "").strip().lower()
        try:
            if op == "list_tabs":
                tabs = browser_tabs.list_tabs(hwnd)
                return AppActionResult(
                    ok=True,
                    verified=True,
                    app_id=self.app_id,
                    operation=op,
                    method="uia",
                    data={"tabs": [t.__dict__ for t in tabs], "count": len(tabs)},
                )
            if op == "switch_tab":
                res = browser_tabs.switch_to_tab(str(p.get("query") or ""), hwnd=hwnd)
                ok = bool(res.get("ok"))
                return AppActionResult(
                    ok=ok,
                    verified=ok,
                    app_id=self.app_id,
                    operation=op,
                    method="uia",
                    data=res,
                    error="" if ok else str(res.get("error") or "tab switch failed"),
                )
            if op == "new_tab":
                ok = bool(windows_layout.open_new_tab(hwnd))
                return AppActionResult(
                    ok=ok,
                    verified=ok,
                    app_id=self.app_id,
                    operation=op,
                    method="shortcut",
                    error="" if ok else "no browser window available",
                )
            if op == "close_tab":
                if hwnd:
                    windows_layout.focus_window(hwnd)
                windows_layout.send_key("ctrl", "w")
                return AppActionResult(ok=True, verified=False, app_id=self.app_id, operation=op, method="shortcut")
            if op in {"pin_tab", "unpin_tab", "mute_tab", "unmute_tab"}:
                fn = getattr(browser_tabs, op)
                res = fn(str(p.get("query") or ""), hwnd=hwnd)
                ok = bool(res.get("ok"))
                ver = bool(res.get("verified", ok))
                return AppActionResult(
                    ok=ok,
                    verified=ver,
                    app_id=self.app_id,
                    operation=op,
                    method=str(res.get("method") or "uia"),
                    data=res,
                    error="" if ok else str(res.get("error") or f"{op} failed"),
                )
            if op == "identify_results":
                results = browser_results.extract_search_results(hwnd, elements_override=p.get("elements_override"))
                return AppActionResult(
                    ok=True,
                    verified=True,
                    app_id=self.app_id,
                    operation=op,
                    method="uia",
                    data={"results": [r.__dict__ for r in results], "count": len(results)},
                )
            if op == "open_result":
                res = browser_results.open_result(
                    int(p.get("ordinal") or 1),
                    go_back=bool(p.get("go_back", False)),
                    new_tab=bool(p.get("new_tab", False)),
                    live=bool(p.get("live", True)),
                    elements_override=p.get("elements_override"),
                )
                return AppActionResult(
                    ok=bool(res.get("ok")),
                    verified=bool(res.get("verified")),
                    app_id=self.app_id,
                    operation=op,
                    method="uia",
                    data=res,
                    error="" if res.get("ok") else str(res.get("error") or "failed to open result"),
                )
            if op == "open_url":
                url = str(p.get("url") or "").strip()
                if not url.startswith(("http://", "https://")):
                    return AppActionResult(
                        ok=False,
                        verified=False,
                        app_id=self.app_id,
                        operation=op,
                        method="none",
                        error="only http:// and https:// URLs are allowed",
                    )
                if not hwnd:
                    hwnd = windows_layout.open_browser_window(self.app_id, url)
                    return AppActionResult(
                        ok=bool(hwnd),
                        verified=bool(hwnd),
                        app_id=self.app_id,
                        operation=op,
                        method="protocol",
                        data={"hwnd": hwnd, "url": url},
                        error="" if hwnd else "could not launch browser",
                    )
                ok = bool(windows_layout.navigate(hwnd, url))
                return AppActionResult(
                    ok=ok,
                    verified=ok,
                    app_id=self.app_id,
                    operation=op,
                    method="shortcut",
                    data={"hwnd": hwnd, "url": url},
                    error="" if ok else "navigation failed",
                )
            if op == "read_bookmarks":
                bpath = Path(p["bookmarks_path"]) if p.get("bookmarks_path") else _BOOKMARK_PATHS.get(self.app_id, Path())
                if not bpath or self.app_id == "firefox":
                    return AppActionResult(
                        ok=False,
                        verified=False,
                        app_id=self.app_id,
                        operation=op,
                        method="none",
                        error=f"bookmark reading not supported for {self.display_name}",
                    )
                bms = _read_chromium_bookmarks(bpath, query=str(p.get("query") or ""))
                return AppActionResult(
                    ok=True,
                    verified=True,
                    app_id=self.app_id,
                    operation=op,
                    method="filesystem",
                    data={"bookmarks": bms, "count": len(bms)},
                )
            if op == "read_downloads":
                dl = Path(p["downloads_dir"]) if p.get("downloads_dir") else Path.home() / "Downloads"
                items = (
                    sorted(
                        ({"name": f.name, "size": f.stat().st_size, "mtime": f.stat().st_mtime} for f in dl.iterdir() if f.is_file()),
                        key=lambda x: x["mtime"],
                        reverse=True,
                    )[:25]
                    if dl.is_dir()
                    else []
                )
                return AppActionResult(
                    ok=True,
                    verified=True,
                    app_id=self.app_id,
                    operation=op,
                    method="filesystem",
                    data={"files": items, "count": len(items)},
                )
            if op in {"list_profiles", "select_profile"} and self.app_id == "chrome":
                if op == "select_profile":
                    res = chrome.open_chrome_smart(str(p.get("profile") or ""))
                    return AppActionResult(
                        ok=res.ok,
                        verified=res.verified,
                        app_id=self.app_id,
                        operation=op,
                        method="uia",
                        data={
                            "status": res.status,
                            "selected_profile": res.selected_profile,
                            "visible_profiles": list(res.visible_profiles),
                        },
                        error="" if res.ok else res.reason,
                    )
                local_state = Path(os.environ.get("LOCALAPPDATA", "")) / "Google" / "Chrome" / "User Data" / "Local State"
                profiles: list[str] = []
                if local_state.is_file():
                    raw = json.loads(local_state.read_text(encoding="utf-8", errors="replace"))
                    cache = ((raw.get("profile") or {}).get("info_cache")) or {}
                    profiles = [str(v.get("name") or k) for k, v in cache.items() if isinstance(v, dict)]
                return AppActionResult(
                    ok=True,
                    verified=True,
                    app_id=self.app_id,
                    operation=op,
                    method="filesystem",
                    data={"profiles": profiles, "count": len(profiles)},
                )
            if op == "inspect_page":
                st = self.inspect_state(identity)
                return AppActionResult(
                    ok=True,
                    verified=bool(st.hwnd or st.active_url),
                    app_id=self.app_id,
                    operation=op,
                    method="uia",
                    data={"title": st.window_title, "url": st.active_url, "tab_count": st.controls_count},
                )
            return AppActionResult(
                ok=False,
                verified=False,
                app_id=self.app_id,
                operation=op,
                method="none",
                error=f"unsupported browser operation {op!r}",
            )
        except Exception as exc:
            return AppActionResult(
                ok=False,
                verified=False,
                app_id=self.app_id,
                operation=op,
                method="none",
                error=str(exc),
                recovery_hint="Ensure the browser window is open and unlocked, then retry.",
            )
