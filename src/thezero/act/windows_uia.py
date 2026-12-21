"""Lightweight Windows UI Automation (UIA) reader via ctypes COM (no extra dependencies).

Provides:
- `element_chain(gx, gy, depth=4)` returning `AXElement`s for `Brain` and `SafetyGate`.
- `foreground_elements(...)` returning `ElementTable`-compatible dicts for the active window.

All calls fail soft (return `[]`) and exclude password fields (`CurrentIsPassword`).
"""

from __future__ import annotations

import ctypes
import sys
import time
import uuid
from ctypes import wintypes
from typing import Any

from .._win32 import ensure_dpi_aware
from .ax import AXElement

_CLSID_CUIAutomation = "FF48DBA4-60EF-4201-AA87-54103EEF594E"
_IID_IUIAutomation = "30CBE57D-D9D0-452A-AB13-7AC5AC4825EE"

_UIA_INVOKE_PATTERN_ID = 10000
_UIA_VALUE_PATTERN_ID = 10002
_UIA_EXPAND_COLLAPSE_PATTERN_ID = 10005
_UIA_SELECTION_ITEM_PATTERN_ID = 10010
_UIA_TOGGLE_PATTERN_ID = 10015
_UIA_SCROLL_ITEM_PATTERN_ID = 10017

_TOGGLE_STATES = {0: "off", 1: "on", 2: "indeterminate"}
_EXPAND_STATES = {0: "collapsed", 1: "expanded", 2: "partial", 3: "leaf"}

# Map UIA ControlType IDs to canonical AX-style roles understood by SafetyGate / ElementTable.
_UIA_ROLES: dict[int, str] = {
    50000: "AXButton",
    50001: "AXCalendar",
    50002: "AXCheckBox",
    50003: "AXComboBox",
    50004: "AXTextField",  # Edit
    50005: "AXLink",
    50006: "AXImage",
    50007: "AXListItem",
    50008: "AXList",
    50009: "AXMenu",
    50010: "AXMenuBar",
    50011: "AXMenuItem",
    50012: "AXProgressIndicator",
    50013: "AXRadioButton",
    50014: "AXScrollBar",
    50015: "AXSlider",
    50016: "AXIncrementor",
    50017: "AXStatusBar",
    50018: "AXTabGroup",
    50019: "AXTab",
    50020: "AXStaticText",
    50021: "AXToolbar",
    50022: "AXTooltip",
    50023: "AXOutline",
    50024: "AXOutlineRow",
    50025: "AXGroup",
    50026: "AXStaticText",
    50027: "AXGroup",
    50028: "AXTable",
    50029: "AXCell",
    50030: "AXDocument",
    50031: "AXSplitGroup",
    50032: "AXWindow",
    50033: "AXGroup",  # Pane
    50034: "AXHeader",
    50035: "AXHeaderItem",
    50036: "AXTable",
    50037: "AXTitleBar",
    50038: "AXSeparator",
}

_INTERACTIVE_ROLES = frozenset(
    {
        "AXButton",
        "AXCheckBox",
        "AXComboBox",
        "AXTextField",
        "AXLink",
        "AXListItem",
        "AXMenuItem",
        "AXRadioButton",
        "AXSlider",
        "AXTab",
        "AXOutlineRow",
        "AXCell",
    }
)


class _GUID(ctypes.Structure):
    _fields_ = [
        ("Data1", wintypes.ULONG),
        ("Data2", wintypes.USHORT),
        ("Data3", wintypes.USHORT),
        ("Data4", ctypes.c_ubyte * 8),
    ]


def _make_guid(text: str) -> _GUID:
    u = uuid.UUID(text)
    return _GUID(u.time_low, u.time_mid, u.time_hi_version, (ctypes.c_ubyte * 8)(*u.bytes[8:]))


def _vtable(ptr: ctypes.c_void_p) -> ctypes.POINTER(ctypes.c_void_p):
    return ctypes.cast(ctypes.cast(ptr, ctypes.POINTER(ctypes.c_void_p))[0], ctypes.POINTER(ctypes.c_void_p))


class _UIA:
    """Thin per-thread ctypes wrapper for IUIAutomation."""

    def __init__(self) -> None:
        self._ole32 = ctypes.OleDLL("ole32")
        self._oleaut32 = ctypes.WinDLL("oleaut32")
        self._user32 = ctypes.WinDLL("user32", use_last_error=True)
        try:
            # COINIT_APARTMENTTHREADED (0x2) | COINIT_DISABLE_OLE1DDE (0x4)
            self._ole32.CoInitializeEx(None, 0x2 | 0x4)
        except OSError:
            pass
        self._uia = ctypes.c_void_p()
        hr = self._ole32.CoCreateInstance(
            ctypes.byref(_make_guid(_CLSID_CUIAutomation)),
            None,
            1,
            ctypes.byref(_make_guid(_IID_IUIAutomation)),
            ctypes.byref(self._uia),
        )
        if hr != 0 or not self._uia.value:
            raise OSError(hr, "CoCreateInstance(CUIAutomation) failed")
        vt = _vtable(self._uia)
        self._el_from_hwnd = ctypes.WINFUNCTYPE(
            ctypes.c_long, ctypes.c_void_p, wintypes.HWND, ctypes.POINTER(ctypes.c_void_p)
        )(vt[6])
        self._el_from_point = ctypes.WINFUNCTYPE(
            ctypes.c_long, ctypes.c_void_p, wintypes.POINT, ctypes.POINTER(ctypes.c_void_p)
        )(vt[7])
        self._get_control_walker = ctypes.WINFUNCTYPE(
            ctypes.c_long, ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p)
        )(vt[14])

        self._walker = ctypes.c_void_p()
        if self._get_control_walker(self._uia, ctypes.byref(self._walker)) == 0 and self._walker.value:
            wvt = _vtable(self._walker)
            self._w_parent = ctypes.WINFUNCTYPE(
                ctypes.c_long, ctypes.c_void_p, ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p)
            )(wvt[4])
            self._w_first = ctypes.WINFUNCTYPE(
                ctypes.c_long, ctypes.c_void_p, ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p)
            )(wvt[5])
            self._w_next = ctypes.WINFUNCTYPE(
                ctypes.c_long, ctypes.c_void_p, ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p)
            )(wvt[7])
        else:
            self._walker = ctypes.c_void_p()

    def release(self, ptr: ctypes.c_void_p | None) -> None:
        if ptr is not None and ptr.value:
            try:
                vt = _vtable(ptr)
                ctypes.WINFUNCTYPE(wintypes.ULONG, ctypes.c_void_p)(vt[2])(ptr)
            except Exception:
                pass

    def _bstr(self, fn, ptr: ctypes.c_void_p) -> str:
        b = ctypes.c_void_p()
        if fn(ptr, ctypes.byref(b)) == 0 and b.value:
            try:
                return ctypes.wstring_at(b.value) or ""
            finally:
                self._oleaut32.SysFreeString(b)
        return ""

    def read_props(self, el: ctypes.c_void_p) -> dict[str, Any]:
        evt = _vtable(el)
        set_focus = ctypes.WINFUNCTYPE(ctypes.c_long, ctypes.c_void_p)(evt[3])
        get_pat = ctypes.WINFUNCTYPE(ctypes.c_long, ctypes.c_void_p, ctypes.c_int, ctypes.POINTER(ctypes.c_void_p))(
            evt[16]
        )
        get_ct = ctypes.WINFUNCTYPE(ctypes.c_long, ctypes.c_void_p, ctypes.POINTER(ctypes.c_int))(evt[21])
        get_name = ctypes.WINFUNCTYPE(ctypes.c_long, ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p))(evt[23])
        get_focus = ctypes.WINFUNCTYPE(ctypes.c_long, ctypes.c_void_p, ctypes.POINTER(wintypes.BOOL))(evt[26])
        get_en = ctypes.WINFUNCTYPE(ctypes.c_long, ctypes.c_void_p, ctypes.POINTER(wintypes.BOOL))(evt[28])
        get_auto_id = ctypes.WINFUNCTYPE(ctypes.c_long, ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p))(evt[29])
        get_pw = ctypes.WINFUNCTYPE(ctypes.c_long, ctypes.c_void_p, ctypes.POINTER(wintypes.BOOL))(evt[35])
        get_off = ctypes.WINFUNCTYPE(ctypes.c_long, ctypes.c_void_p, ctypes.POINTER(wintypes.BOOL))(evt[38])
        get_rect = ctypes.WINFUNCTYPE(ctypes.c_long, ctypes.c_void_p, ctypes.POINTER(wintypes.RECT))(evt[43])
        _ = set_focus

        pw = wintypes.BOOL(False)
        get_pw(el, ctypes.byref(pw))
        if pw.value:
            return {"password": True, "role": "AXSecureTextField"}

        ct = ctypes.c_int(0)
        get_ct(el, ctypes.byref(ct))
        en = wintypes.BOOL(True)
        get_en(el, ctypes.byref(en))
        off = wintypes.BOOL(False)
        get_off(el, ctypes.byref(off))
        foc = wintypes.BOOL(False)
        get_focus(el, ctypes.byref(foc))
        rc = wintypes.RECT()
        has_rc = get_rect(el, ctypes.byref(rc)) == 0
        name = self._bstr(get_name, el).strip()
        auto_id = self._bstr(get_auto_id, el).strip()
        role = _UIA_ROLES.get(int(ct.value), "AXElement")

        val_text = ""
        read_only: bool | None = None
        if role in {"AXTextField", "AXComboBox", "AXDocument"}:
            vp = ctypes.c_void_p()
            if get_pat(el, _UIA_VALUE_PATTERN_ID, ctypes.byref(vp)) == 0 and vp.value:
                try:
                    vvt = _vtable(vp)
                    get_val = ctypes.WINFUNCTYPE(ctypes.c_long, ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p))(vvt[4])
                    val_text = self._bstr(get_val, vp).strip()[:160]
                    get_ro = ctypes.WINFUNCTYPE(ctypes.c_long, ctypes.c_void_p, ctypes.POINTER(wintypes.BOOL))(vvt[5])
                    ro = wintypes.BOOL(False)
                    if get_ro(vp, ctypes.byref(ro)) == 0:
                        read_only = bool(ro.value)
                except Exception:
                    pass
                finally:
                    self.release(vp)

        toggle_state: str | None = None
        if role in {"AXCheckBox", "AXButton", "AXMenuItem"}:
            tp = ctypes.c_void_p()
            if get_pat(el, _UIA_TOGGLE_PATTERN_ID, ctypes.byref(tp)) == 0 and tp.value:
                try:
                    tvt = _vtable(tp)
                    get_ts = ctypes.WINFUNCTYPE(ctypes.c_long, ctypes.c_void_p, ctypes.POINTER(ctypes.c_int))(tvt[4])
                    ts = ctypes.c_int(0)
                    if get_ts(tp, ctypes.byref(ts)) == 0:
                        toggle_state = _TOGGLE_STATES.get(int(ts.value), "unknown")
                except Exception:
                    pass
                finally:
                    self.release(tp)

        expand_state: str | None = None
        if role in {"AXComboBox", "AXMenuItem", "AXButton", "AXOutlineRow", "AXListItem"}:
            ep = ctypes.c_void_p()
            if get_pat(el, _UIA_EXPAND_COLLAPSE_PATTERN_ID, ctypes.byref(ep)) == 0 and ep.value:
                try:
                    evt_p = _vtable(ep)
                    get_es = ctypes.WINFUNCTYPE(ctypes.c_long, ctypes.c_void_p, ctypes.POINTER(ctypes.c_int))(evt_p[5])
                    es = ctypes.c_int(0)
                    if get_es(ep, ctypes.byref(es)) == 0:
                        expand_state = _EXPAND_STATES.get(int(es.value), "unknown")
                except Exception:
                    pass
                finally:
                    self.release(ep)

        selected: bool | None = None
        if role in {"AXOutlineRow", "AXListItem", "AXTab", "AXRadioButton"}:
            sp = ctypes.c_void_p()
            if get_pat(el, _UIA_SELECTION_ITEM_PATTERN_ID, ctypes.byref(sp)) == 0 and sp.value:
                try:
                    svt = _vtable(sp)
                    get_sel = ctypes.WINFUNCTYPE(ctypes.c_long, ctypes.c_void_p, ctypes.POINTER(wintypes.BOOL))(svt[6])
                    b = wintypes.BOOL(False)
                    if get_sel(sp, ctypes.byref(b)) == 0:
                        selected = bool(b.value)
                except Exception:
                    pass
                finally:
                    self.release(sp)

        out: dict[str, Any] = {
            "password": False,
            "role": role,
            "title": name[:160],
            "id": auto_id[:80],
            "enabled": bool(en.value),
            "offscreen": bool(off.value),
            "focused": bool(foc.value),
            "x": float(rc.left) if has_rc else 0.0,
            "y": float(rc.top) if has_rc else 0.0,
            "w": float(max(0, rc.right - rc.left)) if has_rc else 0.0,
            "h": float(max(0, rc.bottom - rc.top)) if has_rc else 0.0,
        }
        if val_text:
            out["value"] = val_text
        if read_only is not None:
            out["read_only"] = read_only
        if selected is not None:
            out["selected"] = selected
        if toggle_state is not None:
            out["toggle_state"] = toggle_state
        if expand_state is not None:
            out["expand_state"] = expand_state
        return out

    def try_pattern_action(
        self,
        el: ctypes.c_void_p,
        action: str = "auto",
        *,
        value: str | None = None,
    ) -> tuple[bool, str]:
        """Execute a semantic UIA pattern action (`auto|invoke|select|toggle|expand|collapse|scroll_into_view|focus|set_value`)."""
        evt = _vtable(el)
        act = (action or "auto").strip().lower()
        if act == "focus":
            set_focus = ctypes.WINFUNCTYPE(ctypes.c_long, ctypes.c_void_p)(evt[3])
            return set_focus(el) == 0, "uia_focus"
        get_pat = ctypes.WINFUNCTYPE(ctypes.c_long, ctypes.c_void_p, ctypes.c_int, ctypes.POINTER(ctypes.c_void_p))(
            evt[16]
        )

        def _scroll_into_view() -> bool:
            sip = ctypes.c_void_p()
            if get_pat(el, _UIA_SCROLL_ITEM_PATTERN_ID, ctypes.byref(sip)) == 0 and sip.value:
                try:
                    svt = _vtable(sip)
                    fn = ctypes.WINFUNCTYPE(ctypes.c_long, ctypes.c_void_p)(svt[3])
                    return fn(sip) == 0
                except Exception:
                    return False
                finally:
                    self.release(sip)
            return False

        def _do_select() -> bool:
            sp = ctypes.c_void_p()
            if get_pat(el, _UIA_SELECTION_ITEM_PATTERN_ID, ctypes.byref(sp)) == 0 and sp.value:
                try:
                    svt = _vtable(sp)
                    return ctypes.WINFUNCTYPE(ctypes.c_long, ctypes.c_void_p)(svt[3])(sp) == 0
                except Exception:
                    return False
                finally:
                    self.release(sp)
            return False

        def _do_invoke() -> bool:
            ip = ctypes.c_void_p()
            if get_pat(el, _UIA_INVOKE_PATTERN_ID, ctypes.byref(ip)) == 0 and ip.value:
                try:
                    ivt = _vtable(ip)
                    return ctypes.WINFUNCTYPE(ctypes.c_long, ctypes.c_void_p)(ivt[3])(ip) == 0
                except Exception:
                    return False
                finally:
                    self.release(ip)
            return False

        def _do_toggle() -> bool:
            tp = ctypes.c_void_p()
            if get_pat(el, _UIA_TOGGLE_PATTERN_ID, ctypes.byref(tp)) == 0 and tp.value:
                try:
                    tvt = _vtable(tp)
                    return ctypes.WINFUNCTYPE(ctypes.c_long, ctypes.c_void_p)(tvt[3])(tp) == 0
                except Exception:
                    return False
                finally:
                    self.release(tp)
            return False

        def _do_expand(collapse: bool = False) -> bool:
            ep = ctypes.c_void_p()
            if get_pat(el, _UIA_EXPAND_COLLAPSE_PATTERN_ID, ctypes.byref(ep)) == 0 and ep.value:
                try:
                    evp = _vtable(ep)
                    idx = 4 if collapse else 3
                    return ctypes.WINFUNCTYPE(ctypes.c_long, ctypes.c_void_p)(evp[idx])(ep) == 0
                except Exception:
                    return False
                finally:
                    self.release(ep)
            return False

        def _do_set_value(text: str) -> bool:
            vp = ctypes.c_void_p()
            if get_pat(el, _UIA_VALUE_PATTERN_ID, ctypes.byref(vp)) == 0 and vp.value:
                bstr = None
                try:
                    vvt = _vtable(vp)
                    get_ro = ctypes.WINFUNCTYPE(ctypes.c_long, ctypes.c_void_p, ctypes.POINTER(wintypes.BOOL))(vvt[5])
                    ro = wintypes.BOOL(False)
                    if get_ro(vp, ctypes.byref(ro)) == 0 and ro.value:
                        return False
                    self._oleaut32.SysAllocString.argtypes = [ctypes.c_wchar_p]
                    self._oleaut32.SysAllocString.restype = ctypes.c_void_p
                    bstr = ctypes.c_void_p(self._oleaut32.SysAllocString(text))
                    if not bstr.value:
                        return False
                    set_fn = ctypes.WINFUNCTYPE(ctypes.c_long, ctypes.c_void_p, ctypes.c_void_p)(vvt[3])
                    return set_fn(vp, bstr) == 0
                except Exception:
                    return False
                finally:
                    if bstr is not None and bstr.value:
                        self._oleaut32.SysFreeString(bstr)
                    self.release(vp)
            return False

        if act == "scroll_into_view":
            return (_scroll_into_view(), "uia_scroll_into_view")
        if act == "set_value":
            if value is None:
                return False, "missing_value"
            return (True, "uia_set_value") if _do_set_value(value) else (False, "no_value_pattern")
        if act == "select":
            return (True, "uia_select") if _do_select() else (False, "no_select_pattern")
        if act == "invoke":
            return (True, "uia_invoke") if _do_invoke() else (False, "no_invoke_pattern")
        if act == "toggle":
            return (True, "uia_toggle") if _do_toggle() else (False, "no_toggle_pattern")
        if act == "expand":
            return (True, "uia_expand") if _do_expand(False) else (False, "no_expand_pattern")
        if act == "collapse":
            return (True, "uia_collapse") if _do_expand(True) else (False, "no_collapse_pattern")

        # Default "auto": Select -> Toggle -> Invoke -> Expand
        if _do_select():
            return True, "uia_select"
        if _do_invoke():
            return True, "uia_invoke"
        if _do_toggle():
            return True, "uia_toggle"
        if _do_expand(False):
            return True, "uia_expand"
        return False, "no_pattern"

    def try_activate(self, el: ctypes.c_void_p, *, focus_only: bool = False) -> tuple[bool, str]:
        """Try UIA SetFocus / SelectionItemPattern.Select / InvokePattern.Invoke / Toggle / Expand on `el`."""
        return self.try_pattern_action(el, "focus" if focus_only else "auto")

    def close(self) -> None:
        self.release(self._walker)
        self.release(self._uia)
        self._walker = ctypes.c_void_p()
        self._uia = ctypes.c_void_p()


def element_chain(gx: float, gy: float, depth: int = 4) -> list[AXElement]:
    """Return the Windows UIA element at `(gx, gy)` plus up to `depth` ancestors."""
    if sys.platform != "win32":
        return []
    ensure_dpi_aware()
    try:
        uia = _UIA()
    except Exception:
        return []
    try:
        el = ctypes.c_void_p()
        if uia._el_from_point(uia._uia, wintypes.POINT(int(round(gx)), int(round(gy))), ctypes.byref(el)) != 0:
            return []
        if not el.value:
            return []
        chain: list[AXElement] = []
        cur = el
        for _ in range(depth + 1):
            props = uia.read_props(cur)
            if props.get("password"):
                chain.append(AXElement(role="AXSecureTextField"))
            else:
                chain.append(
                    AXElement(
                        role=str(props.get("role", "")),
                        title=str(props.get("title", "")),
                        description=str(props.get("id", "")),
                        x=float(props.get("x", 0.0)),
                        y=float(props.get("y", 0.0)),
                        w=float(props.get("w", 0.0)),
                        h=float(props.get("h", 0.0)),
                    )
                )
            if not uia._walker.value:
                break
            nxt = ctypes.c_void_p()
            hr = uia._w_parent(uia._walker, cur, ctypes.byref(nxt))
            if cur is not el:
                uia.release(cur)
            if hr != 0 or not nxt.value:
                break
            cur = nxt
            if len(chain) >= depth + 1:
                uia.release(cur)
                break
        else:
            if cur is not el:
                uia.release(cur)
        uia.release(el)
        return chain
    except Exception:
        return []
    finally:
        uia.close()


def foreground_elements(
    *,
    frame_width: int,
    frame_height: int,
    screen_origin: tuple[int, int] = (0, 0),
    screen_size: tuple[int, int] | None = None,
    hwnd: int | None = None,
    max_elements: int = 150,
    max_nodes: int = 800,
    max_depth: int = 14,
    time_budget_s: float = 0.20,
    include_static_text: bool = False,
) -> list[dict[str, Any]]:
    """Capture interactive UIA elements of `hwnd` (or foreground window) mapped into frame pixels."""
    if sys.platform != "win32":
        return []
    ensure_dpi_aware()
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    target_hwnd = int(hwnd) if hwnd else int(user32.GetForegroundWindow() or 0)
    if not target_hwnd:
        return []
    if screen_size is None:
        sw = int(user32.GetSystemMetrics(0) or frame_width or 1920)
        sh = int(user32.GetSystemMetrics(1) or frame_height or 1080)
    else:
        sw, sh = screen_size
    sx = frame_width / max(1, sw)
    sy = frame_height / max(1, sh)
    ox, oy = screen_origin

    try:
        uia = _UIA()
    except Exception:
        return []
    out: list[dict[str, Any]] = []
    visited = 0
    deadline = time.monotonic() + time_budget_s
    try:
        if not uia._walker.value:
            return []
        root = ctypes.c_void_p()
        if uia._el_from_hwnd(uia._uia, wintypes.HWND(target_hwnd), ctypes.byref(root)) != 0 or not root.value:
            return []

        stack: list[tuple[ctypes.c_void_p, int, str]] = [(root, 0, "")]
        while stack and visited < max_nodes and len(out) < max_elements and time.monotonic() < deadline:
            node, depth, layer = stack.pop()
            visited += 1
            props = uia.read_props(node)
            if props.get("password"):
                uia.release(node)
                continue
            role = str(props.get("role", ""))
            w, h = float(props.get("w", 0.0)), float(props.get("h", 0.0))
            title = str(props.get("title", ""))
            auto_id = str(props.get("id", ""))
            val = str(props.get("value", ""))
            cur_layer = "dialog" if role == "AXDialog" else layer
            want_role = role in _INTERACTIVE_ROLES or (include_static_text and role == "AXStaticText")
            if (
                not props.get("offscreen")
                and w >= 4
                and h >= 4
                and (want_role or (title and role in {"AXWindow", "AXDialog", "AXTabGroup", "AXToolbar", "AXOutline"}))
                and (title or auto_id or val or role == "AXTextField")
            ):
                fx = round((float(props["x"]) - ox) * sx, 1)
                fy = round((float(props["y"]) - oy) * sy, 1)
                fw = round(w * sx, 1)
                fh = round(h * sy, 1)
                if 0 <= fx < frame_width and 0 <= fy < frame_height:
                    row: dict[str, Any] = {
                        "role": role,
                        "title": title,
                        "id": auto_id,
                        "x": fx,
                        "y": fy,
                        "w": fw,
                        "h": fh,
                        "enabled": bool(props.get("enabled", True)),
                        "focused": bool(props.get("focused", False)),
                    }
                    if val:
                        row["value"] = val
                    if "selected" in props:
                        row["selected"] = bool(props["selected"])
                    if "toggle_state" in props:
                        row["toggle_state"] = props["toggle_state"]
                    if "expand_state" in props:
                        row["expand_state"] = props["expand_state"]
                    if "read_only" in props:
                        row["read_only"] = bool(props["read_only"])
                    if cur_layer:
                        row["layer"] = cur_layer
                    out.append(row)
            if depth < max_depth:
                child = ctypes.c_void_p()
                if uia._w_first(uia._walker, node, ctypes.byref(child)) == 0 and child.value:
                    children: list[ctypes.c_void_p] = []
                    cur = child
                    while cur.value and len(children) < 120:
                        children.append(cur)
                        nxt = ctypes.c_void_p()
                        if uia._w_next(uia._walker, cur, ctypes.byref(nxt)) != 0 or not nxt.value:
                            break
                        cur = nxt
                    for c in reversed(children):
                        stack.append((c, depth + 1, cur_layer))
            uia.release(node)
        while stack:
            n, _, _ = stack.pop()
            uia.release(n)
        return out
    except Exception:
        return out
    finally:
        uia.close()


def list_top_windows() -> list[dict[str, Any]]:
    """Enumerate visible top-level non-cloaked windows with HWND, PID, exe name, class, and title."""
    if sys.platform != "win32":
        return []
    ensure_dpi_aware()
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    kernel32.OpenProcess.restype = wintypes.HANDLE
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel32.CloseHandle.restype = wintypes.BOOL
    try:
        dwmapi = ctypes.WinDLL("dwmapi")
    except Exception:
        dwmapi = None

    fg = int(user32.GetForegroundWindow() or 0)
    results: list[dict[str, Any]] = []
    WNDENUMPROC = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

    def cb(hwnd, _lp):
        try:
            if not user32.IsWindowVisible(hwnd):
                return True
            if dwmapi is not None:
                cloaked = wintypes.INT(0)
                if dwmapi.DwmGetWindowAttribute(hwnd, 14, ctypes.byref(cloaked), ctypes.sizeof(cloaked)) == 0:
                    if cloaked.value:
                        return True
            n = int(user32.GetWindowTextLengthW(hwnd) or 0)
            if n <= 0:
                return True
            tbuf = ctypes.create_unicode_buffer(n + 1)
            user32.GetWindowTextW(hwnd, tbuf, n + 1)
            title = tbuf.value.strip()
            if not title:
                return True
            cls_buf = ctypes.create_unicode_buffer(128)
            cls_len = int(user32.GetClassNameW(hwnd, cls_buf, len(cls_buf)) or 0)
            wclass = cls_buf.value[:cls_len].strip() if cls_len > 0 else ""

            pid_val = wintypes.DWORD(0)
            user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid_val))
            pid = int(pid_val.value)
            exe = ""
            if pid:
                h = kernel32.OpenProcess(0x1000, False, pid)
                if h:
                    try:
                        pbuf = ctypes.create_unicode_buffer(512)
                        sz = wintypes.DWORD(len(pbuf))
                        if kernel32.QueryFullProcessImageNameW(h, 0, pbuf, ctypes.byref(sz)):
                            exe = pbuf.value.rsplit("\\", 1)[-1]
                    finally:
                        kernel32.CloseHandle(h)
            rc = wintypes.RECT()
            user32.GetWindowRect(hwnd, ctypes.byref(rc))
            results.append(
                {
                    "hwnd": int(hwnd),
                    "pid": pid,
                    "exe": exe,
                    "class": wclass,
                    "title": title,
                    "minimized": bool(user32.IsIconic(hwnd)),
                    "foreground": int(hwnd) == fg,
                    "rect": (int(rc.left), int(rc.top), int(rc.right - rc.left), int(rc.bottom - rc.top)),
                }
            )
        except Exception:
            pass
        return True

    user32.EnumWindows(WNDENUMPROC(cb), 0)
    return results


def focus_window(hwnd: int) -> bool:
    """Restore if minimized and focus `hwnd`, returning True when foregrounded."""
    if sys.platform != "win32" or not hwnd:
        return False
    ensure_dpi_aware()
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    h = wintypes.HWND(int(hwnd))
    if not user32.IsWindow(h):
        return False
    try:
        if user32.IsIconic(h):
            user32.ShowWindow(h, 9)  # SW_RESTORE
        if int(user32.GetForegroundWindow() or 0) == int(hwnd):
            return True
        user32.SetForegroundWindow(h)
        if int(user32.GetForegroundWindow() or 0) == int(hwnd):
            return True
        # AttachThreadInput fallback when Windows blocks cross-process SetForegroundWindow
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        fg = user32.GetForegroundWindow()
        cur_tid = kernel32.GetCurrentThreadId()
        fg_tid = user32.GetWindowThreadProcessId(fg, None) if fg else 0
        if fg_tid and fg_tid != cur_tid:
            user32.AttachThreadInput(cur_tid, fg_tid, True)
            try:
                user32.BringWindowToTop(h)
                user32.SetForegroundWindow(h)
            finally:
                user32.AttachThreadInput(cur_tid, fg_tid, False)
        return int(user32.GetForegroundWindow() or 0) == int(hwnd)
    except Exception:
        return False


def invoke_uia_element(
    hwnd: int,
    *,
    title: str = "",
    auto_id: str = "",
    roles: set[str] | None = None,
    prefer_left_pane: bool = False,
    focus_only: bool = False,
    action: str | None = None,
    value: str | None = None,
    expected_rect: tuple[int, int, int, int] | None = None,
    rect_tolerance: int = 40,
    max_nodes: int = 1200,
    max_depth: int = 16,
    time_budget_s: float = 0.35,
) -> dict[str, Any] | None:
    """Find a matching enabled UIA control inside `hwnd`, validate freshness, and invoke/select/toggle/set_value."""
    if sys.platform != "win32" or not hwnd:
        return None
    ensure_dpi_aware()
    want_title = title.strip().lower()
    want_id = auto_id.strip().lower()
    if not want_title and not want_id:
        return None
    use_action = action or ("focus" if focus_only else "auto")
    try:
        uia = _UIA()
    except Exception:
        return None

    best_score = -1.0
    best_props: dict[str, Any] | None = None
    best_el: ctypes.c_void_p | None = None
    visited = 0
    deadline = time.monotonic() + time_budget_s
    try:
        if not uia._walker.value:
            return None
        root = ctypes.c_void_p()
        if uia._el_from_hwnd(uia._uia, wintypes.HWND(int(hwnd)), ctypes.byref(root)) != 0 or not root.value:
            return None
        root_props = uia.read_props(root)
        win_x = float(root_props.get("x", 0.0))
        win_w = max(1.0, float(root_props.get("w", 1200.0)))

        stack: list[tuple[ctypes.c_void_p, int]] = [(root, 0)]
        while stack and visited < max_nodes and time.monotonic() < deadline:
            node, depth = stack.pop()
            visited += 1
            props = uia.read_props(node)
            keep_node = False
            if not props.get("password") and not props.get("offscreen") and props.get("enabled", True):
                role = str(props.get("role", ""))
                if roles is None or role in roles:
                    t_low = str(props.get("title", "")).strip().lower()
                    i_low = str(props.get("id", "")).strip().lower()
                    score = 0.0
                    if want_id and i_low == want_id:
                        score += 2.0
                    if want_title:
                        if t_low == want_title:
                            score += 1.5
                        elif want_title in t_low and len(t_low) <= len(want_title) + 28:
                            score += 0.9
                    if score > 0:
                        if role in _INTERACTIVE_ROLES:
                            score += 0.4
                        if role in {"AXOutlineRow", "AXListItem", "AXButton", "AXMenuItem", "AXTab", "AXCheckBox", "AXRadioButton", "AXComboBox"}:
                            score += 0.25
                        if prefer_left_pane and float(props.get("x", 0.0)) < win_x + win_w * 0.32:
                            score += 0.45
                        if expected_rect is not None:
                            ex, ey, ew, eh = expected_rect
                            dx = abs(float(props.get("x", 0.0)) - ex)
                            dy = abs(float(props.get("y", 0.0)) - ey)
                            if dx <= rect_tolerance and dy <= rect_tolerance:
                                score += 0.6
                        if score > best_score:
                            if best_el is not None:
                                uia.release(best_el)
                            best_el = node
                            best_score = score
                            best_props = props
                            keep_node = True

            if depth < max_depth:
                child = ctypes.c_void_p()
                if uia._w_first(uia._walker, node, ctypes.byref(child)) == 0 and child.value:
                    children: list[ctypes.c_void_p] = []
                    cur = child
                    while cur.value and len(children) < 120:
                        children.append(cur)
                        nxt = ctypes.c_void_p()
                        if uia._w_next(uia._walker, cur, ctypes.byref(nxt)) != 0 or not nxt.value:
                            break
                        cur = nxt
                    for c in reversed(children):
                        stack.append((c, depth + 1))
            if not keep_node:
                uia.release(node)

        while stack:
            n, _ = stack.pop()
            uia.release(n)

        if best_el is None or best_props is None:
            return None
        stale = False
        if expected_rect is not None:
            ex, ey, _ew, _eh = expected_rect
            if (
                abs(float(best_props.get("x", 0.0)) - ex) > rect_tolerance
                or abs(float(best_props.get("y", 0.0)) - ey) > rect_tolerance
            ):
                stale = True
        if stale:
            uia.release(best_el)
            return {
                "invoked": False,
                "stale": True,
                "method": "stale_rect",
                "title": best_props.get("title", ""),
                "role": best_props.get("role", ""),
                "id": best_props.get("id", ""),
                "x": float(best_props.get("x", 0.0)),
                "y": float(best_props.get("y", 0.0)),
                "w": float(best_props.get("w", 0.0)),
                "h": float(best_props.get("h", 0.0)),
            }

        before_state = {
            k: best_props[k]
            for k in ("value", "selected", "toggle_state", "expand_state", "focused")
            if k in best_props
        }
        if use_action == "rect_only":
            ok, method = False, "uia_rect"
        else:
            ok, method = uia.try_pattern_action(best_el, use_action, value=value)
        after_props = uia.read_props(best_el) if ok else best_props
        uia.release(best_el)
        out: dict[str, Any] = {
            "invoked": ok,
            "stale": False,
            "method": method if ok else "uia_rect",
            "title": after_props.get("title", best_props.get("title", "")),
            "role": after_props.get("role", best_props.get("role", "")),
            "id": after_props.get("id", best_props.get("id", "")),
            "enabled": bool(after_props.get("enabled", True)),
            "x": float(after_props.get("x", best_props.get("x", 0.0))),
            "y": float(after_props.get("y", best_props.get("y", 0.0))),
            "w": float(after_props.get("w", best_props.get("w", 0.0))),
            "h": float(after_props.get("h", best_props.get("h", 0.0))),
            "before_state": before_state,
        }
        for k in ("value", "selected", "toggle_state", "expand_state", "focused", "read_only"):
            if k in after_props:
                out[k] = after_props[k]
        return out
    except Exception:
        if best_el is not None:
            uia.release(best_el)
        return None
    finally:
        uia.close()
