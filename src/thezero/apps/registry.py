"""Application Capability Registry with caching and graceful error isolation."""

from __future__ import annotations

import time
from typing import Any

from .base import AppActionResult, AppAdapter, AppCapability, AppIdentity, AppState, identify_window


class ApplicationRegistry:
    """Central registry consulted by the planner to pick the best application adapter."""

    def __init__(self, *, state_cache_ttl_s: float = 2.0) -> None:
        self._adapters: dict[str, AppAdapter] = {}
        self._state_cache_ttl_s = state_cache_ttl_s
        self._state_cache: dict[tuple[str, int], tuple[float, AppState]] = {}

    def register(self, adapter: AppAdapter) -> None:
        self._adapters[adapter.app_id] = adapter

    def get(self, app_id: str) -> AppAdapter | None:
        return self._adapters.get((app_id or "").strip().lower())

    def resolve_adapter(self, target: str | AppIdentity) -> AppAdapter | None:
        if isinstance(target, AppIdentity):
            direct = self._adapters.get(target.app_id)
            if direct is not None:
                return direct
            for ad in self._adapters.values():
                if ad.matches(target):
                    return ad
            return None
        key = (target or "").strip().lower()
        aliases = {
            "google chrome": "chrome",
            "microsoft edge": "edge",
            "mozilla firefox": "firefox",
            "file explorer": "explorer",
            "vs code": "vscode",
            "visual studio code": "vscode",
            "code": "vscode",
            "windows terminal": "terminal",
            "powershell": "terminal",
            "microsoft excel": "excel",
            "microsoft word": "word",
            "microsoft powerpoint": "powerpoint",
            "ppt": "powerpoint",
            "microsoft outlook": "outlook",
        }
        return self._adapters.get(aliases.get(key, key))

    def identify(self, *, hwnd: int = 0, exe_name: str = "", exe_path: str = "", title: str = "", pid: int = 0) -> AppIdentity:
        return identify_window(hwnd=hwnd, exe_name=exe_name, exe_path=exe_path, title=title, pid=pid)

    def capabilities(self) -> list[AppCapability]:
        return [ad.capability() for ad in self._adapters.values()]

    def capabilities_report(self) -> list[dict[str, Any]]:
        return [
            {
                "app_id": c.app_id,
                "display_name": c.display_name,
                "adapter_available": c.adapter_available,
                "connection_state": c.connection_state,
                "preferred_method": c.preferred_method,
                "supported_operations": list(c.supported_operations),
                "verification_support": c.verification_support,
                "known_limitations": list(c.known_limitations),
            }
            for c in self.capabilities()
        ]

    def inspect_state(self, target: str | AppIdentity, *, use_cache: bool = True) -> AppState | None:
        ad = self.resolve_adapter(target)
        if ad is None:
            return None
        ident = target if isinstance(target, AppIdentity) else None
        key = (ad.app_id, ident.hwnd if ident else 0)
        now = time.monotonic()
        if use_cache and key in self._state_cache:
            ts, cached = self._state_cache[key]
            if (now - ts) <= self._state_cache_ttl_s:
                return cached
        try:
            st = ad.inspect_state(ident)
            self._state_cache[key] = (now, st)
            return st
        except Exception:
            return AppState(app_id=ad.app_id, hwnd=ident.hwnd if ident else 0, connection_state="degraded")

    def invalidate_cache(self, hwnd: int | None = None) -> None:
        if hwnd is None:
            self._state_cache.clear()
        else:
            self._state_cache = {k: v for k, v in self._state_cache.items() if k[1] != hwnd}

    def execute(
        self,
        target: str | AppIdentity,
        operation: str,
        params: dict[str, Any] | None = None,
    ) -> AppActionResult:
        ad = self.resolve_adapter(target)
        ident = target if isinstance(target, AppIdentity) else None
        app_id = ident.app_id if ident else str(target)
        if ad is None:
            return AppActionResult(
                ok=False,
                verified=False,
                app_id=app_id,
                operation=operation,
                method="none",
                error=f"no adapter registered for {app_id!r}",
                recovery_hint="Use generic UniversalActionEngine (UIA/OCR) for unsupported apps.",
            )
        try:
            res = ad.execute(operation, params or {}, identity=ident)
            self.invalidate_cache(ident.hwnd if ident else None)
            return res
        except Exception as exc:
            return AppActionResult(
                ok=False,
                verified=False,
                app_id=ad.app_id,
                operation=operation,
                method="none",
                error=str(exc),
                recovery_hint="Adapter isolated error; core task state remains intact.",
            )
