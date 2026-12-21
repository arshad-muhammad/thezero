"""Phase 5: Universal Application Intelligence & Deep Integration package."""

from __future__ import annotations

from .base import (
    AppActionResult,
    AppAdapter,
    AppCapability,
    AppIdentity,
    AppState,
    ensure_safe_home_path,
    identify_window,
)
from .browser_adapter import BrowserAdapter
from .dev_adapters import NotepadAdapter, TerminalAdapter, VSCodeAdapter
from .explorer_adapter import ExplorerAdapter
from .office_adapter import ExcelAdapter, OutlookAdapter, PowerPointAdapter, WordAdapter
from .registry import ApplicationRegistry


def build_default_registry() -> ApplicationRegistry:
    """Create the default registry with all built-in Windows application adapters."""
    reg = ApplicationRegistry()
    reg.register(BrowserAdapter("chrome"))
    reg.register(BrowserAdapter("edge"))
    reg.register(BrowserAdapter("firefox"))
    reg.register(ExplorerAdapter())
    reg.register(VSCodeAdapter())
    reg.register(TerminalAdapter())
    reg.register(NotepadAdapter())
    reg.register(ExcelAdapter())
    reg.register(WordAdapter())
    reg.register(PowerPointAdapter())
    reg.register(OutlookAdapter())
    return reg


__all__ = [
    "AppActionResult",
    "AppAdapter",
    "AppCapability",
    "AppIdentity",
    "AppState",
    "ApplicationRegistry",
    "BrowserAdapter",
    "ExcelAdapter",
    "ExplorerAdapter",
    "NotepadAdapter",
    "OutlookAdapter",
    "PowerPointAdapter",
    "TerminalAdapter",
    "VSCodeAdapter",
    "WordAdapter",
    "build_default_registry",
    "ensure_safe_home_path",
    "identify_window",
]
