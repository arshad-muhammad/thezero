"""Universal Desktop Action Execution Engine for TheZero (Phase 2).

Implements the semantic execution lifecycle:
    IDENTIFY -> VALIDATE -> EXECUTE -> OBSERVE -> VERIFY

Targeting priority (never clicks stale element references blindly):
    1. UI Automation control patterns (`Value`, `Toggle`, `SelectionItem`, `Invoke`, `ExpandCollapse`, `ScrollItem`, `Focus`)
    2. UI Automation element interaction (re-validated live bounds + tagged pointer glide)
    3. Keyboard navigation (focused control keys / shortcuts)
    4. Local WinRT OCR visual text match
    5. Coordinate-based fallback (last resort only, requires valid focus)

Reuses existing TheZero modules without duplicating handlers:
    - `capture.scene.SceneTracker` / `SceneSnapshot`
    - `act.ledger.ActionLedger`
    - `act.windows_uia` (COM UIA read + pattern execution)
    - `act.windows_layout` (tagged SendInput mouse/keyboard/window helpers)
    - `local_brain` (`find_uia_target`, `find_ocr_target`, `_CREDENTIAL_RE`)
    - `decide.local.risky` & `safety.killswitch.KillSwitch`
"""

from __future__ import annotations

import re
import sys
import threading
import time
import uuid
from dataclasses import dataclass, field
from typing import Any, Callable, Sequence

from ..capture.scene import SceneSnapshot, SceneTracker
from ..commands import Command
from ..decide.local import risky
from ..diagnostics import DiagnosticsHub, global_diagnostics
from ..safety.killswitch import KillSwitch
from . import windows_layout, windows_uia
from .ledger import ActionLedger

_NON_IDEMPOTENT_RE = re.compile(
    r"\b(?:submit|send|pay|purchase|buy|checkout|transfer|delete|remove|erase|format|post|publish|confirm|order)\b",
    re.I,
)


def is_non_idempotent(kind: str, label: str = "") -> bool:
    """Return True for actions that must never be retried automatically after failure/timeout."""
    return bool(_NON_IDEMPOTENT_RE.search(f"{kind} {label}"))


class WindowLockManager:
    """Per-window/app locks and in-flight key tracking preventing concurrent control collisions."""

    def __init__(self) -> None:
        self._meta = threading.Lock()
        self._locks: dict[str, threading.RLock] = {}
        self._inflight: set[str] = set()

    def lock_for(self, key: str) -> threading.RLock:
        k = key or "global"
        with self._meta:
            lk = self._locks.get(k)
            if lk is None:
                lk = threading.RLock()
                self._locks[k] = lk
            return lk

    def try_begin_inflight(self, key: str) -> bool:
        with self._meta:
            if key in self._inflight:
                return False
            self._inflight.add(key)
            return True

    def end_inflight(self, key: str) -> None:
        with self._meta:
            self._inflight.discard(key)

    def active_count(self) -> int:
        with self._meta:
            return len(self._inflight)

_CREDENTIAL_RE = re.compile(
    r"\b(?:pass(?:word|code|phrase)|pin|cvv|cvc|otp|2fa|token|secret|api\s*key|card\s*number|ssn)\b",
    re.I,
)

_ROLE_MAP: dict[str, set[str]] = {
    "button": {"AXButton", "AXMenuButton", "AXSplitButton"},
    "link": {"AXLink"},
    "tab": {"AXTab"},
    "checkbox": {"AXCheckBox"},
    "radio": {"AXRadioButton"},
    "dropdown": {"AXComboBox", "AXPopUpButton", "AXMenuButton"},
    "combobox": {"AXComboBox"},
    "field": {"AXTextField", "AXTextArea", "AXSearchField", "AXDocument"},
    "text": {"AXTextField", "AXTextArea", "AXSearchField", "AXDocument", "AXStaticText"},
    "menu": {"AXMenuItem", "AXMenuButton", "AXMenuBar", "AXMenu"},
    "menuitem": {"AXMenuItem"},
    "item": {"AXListItem", "AXOutlineRow", "AXCell", "AXRow", "AXMenuItem", "AXLink"},
    "file": {"AXListItem", "AXOutlineRow", "AXCell", "AXRow"},
    "folder": {"AXListItem", "AXOutlineRow", "AXCell", "AXRow"},
}

_SHORTCUT_KEYS: dict[str, tuple[str, ...]] = {
    "select_all": ("ctrl", "a"),
    "copy": ("ctrl", "c"),
    "paste": ("ctrl", "v"),
    "cut": ("ctrl", "x"),
    "undo": ("ctrl", "z"),
    "redo": ("ctrl", "y"),
    "next_field": ("tab",),
    "prev_field": ("shift", "tab"),
}

_DESTRUCTIVE_KINDS = frozenset({"delete", "remove", "format", "shutdown", "restart"})


@dataclass(frozen=True)
class ActionTarget:
    """Semantic descriptor for locating and revalidating a Windows UI target."""

    element_id: int | str | None = None
    name: str = ""
    role: str = ""
    auto_id: str = ""
    app: str = ""
    window_title: str = ""
    hwnd: int = 0
    position: tuple[int, int] | None = None
    expected_rect: tuple[int, int, int, int] | None = None
    prefer_left_pane: bool = False
    ordinal: int | None = None
    rect_tolerance: int = 40
    observation: SceneSnapshot | None = None

    @property
    def label(self) -> str:
        if self.name:
            return self.name
        if self.auto_id:
            return self.auto_id
        if self.element_id is not None:
            return f"#{self.element_id}"
        if self.position is not None:
            return f"@{self.position[0]},{self.position[1]}"
        return self.role or "target"


@dataclass(frozen=True)
class ActionRequest:
    """Structured action request for `UniversalActionEngine.execute()`."""

    kind: str
    target: ActionTarget | None = None
    text: str = ""
    keys: tuple[str, ...] = ()
    button: str = "left"
    count: int = 1
    notches: int = -3
    to_position: tuple[int, int] | None = None
    to_target: ActionTarget | None = None
    option: str = ""
    desired_state: bool | None = None
    timeout_s: float = 5.0
    max_retries: int = 1
    allow_ocr: bool = True
    allow_coordinates: bool = True
    allow_duplicate: bool = False
    risky_hint: bool = False
    verify: Callable[[SceneSnapshot, SceneSnapshot], tuple[bool, str]] | None = None


@dataclass(frozen=True)
class ActionOutcome:
    """Structured result returned by every action execution."""

    action_id: int
    task_id: str
    kind: str
    status: str  # verified|executed_unverified|skipped_duplicate|blocked_safety|cancelled|stale_target|not_found|failed|timeout
    ok: bool
    verified: bool
    method: str  # uia_pattern|uia_element|keyboard|ocr|coordinates|os_api|none
    reason: str
    elapsed_ms: float
    attempts: int = 1
    target_info: dict[str, Any] = field(default_factory=dict)
    before: SceneSnapshot | None = None
    after: SceneSnapshot | None = None
    dialog_detected: str = ""


@dataclass(frozen=True)
class ActionStep:
    """One step in a dependent multi-step workflow."""

    request: ActionRequest
    wait_until: Callable[[SceneSnapshot], bool] | None = None
    wait_timeout_s: float = 3.0
    poll_interval_s: float = 0.08
    description: str = ""


@dataclass(frozen=True)
class SequenceOutcome:
    """Result of executing a dependent multi-step `ActionStep` sequence."""

    task_id: str
    ok: bool
    completed_steps: int
    total_steps: int
    outcomes: tuple[ActionOutcome, ...]
    stopped_reason: str = ""


def _roles_for(role: str) -> set[str] | None:
    if not role:
        return None
    low = role.strip().lower()
    if role.startswith("AX"):
        return {role}
    return _ROLE_MAP.get(low)


def _center_of(info: dict[str, Any]) -> tuple[int, int] | None:
    if "x" in info and "y" in info and "w" in info and "h" in info and float(info.get("w") or 0) > 0:
        # Distinguish `find_uia_target` (x/y are center, left/top are origin) vs raw UIA (x/y are left/top).
        if "left" in info and "top" in info:
            return int(info["x"]), int(info["y"])
        return int(float(info["x"]) + float(info["w"]) / 2), int(float(info["y"]) + float(info["h"]) / 2)
    if "x" in info and "y" in info:
        return int(info["x"]), int(info["y"])
    return None


def _is_toggle_satisfied(desired: bool | None, state: str | None) -> bool:
    if desired is None or not state:
        return False
    return (desired is True and state == "on") or (desired is False and state == "off")


class UniversalActionEngine:
    """Reusable semantic action execution engine built on TheZero's perception & safety layers."""

    def __init__(
        self,
        *,
        scene: SceneTracker | None = None,
        ledger: ActionLedger | None = None,
        killswitch: KillSwitch | None = None,
        diagnostics: DiagnosticsHub | None = None,
        lock_manager: WindowLockManager | None = None,
        live: bool = True,
        on_confirm: Callable[[str], bool] | None = None,
        on_highlight: Callable[[str, dict[str, Any]], None] | None = None,
        elements_provider: Callable[[int], list[dict[str, Any]]] | None = None,
        uia_invoker: Callable[..., dict[str, Any] | None] | None = None,
        ocr_finder: Callable[..., dict[str, Any] | None] | None = None,
        focus_fn: Callable[[int], bool] | None = None,
        list_windows_fn: Callable[[], list[dict[str, Any]]] | None = None,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.scene = scene or SceneTracker()
        self.ledger = ledger or ActionLedger()
        self.killswitch = killswitch or KillSwitch()
        self.diagnostics = diagnostics or global_diagnostics()
        self.locks = lock_manager or WindowLockManager()
        self.live = live
        self.on_confirm = on_confirm
        self.on_highlight = on_highlight
        self._elements_provider = elements_provider
        self._uia_invoker = uia_invoker or windows_uia.invoke_uia_element
        self._ocr_finder = ocr_finder
        self._focus_fn = focus_fn or windows_uia.focus_window
        self._list_windows_fn = list_windows_fn or windows_uia.list_top_windows
        self._clock = clock

    # ── Condition-based waiting (replaces blind fixed delays) ──────────────────

    def wait_for_condition(
        self,
        predicate: Callable[[SceneSnapshot], bool],
        *,
        timeout_s: float = 3.0,
        poll_interval_s: float = 0.08,
        refresh_uia: bool = False,
    ) -> tuple[bool, SceneSnapshot]:
        """Poll refreshed perception until `predicate(snapshot)` returns True, killswitch fires, or timeout."""
        deadline = self._clock() + max(0.05, float(timeout_s))
        snap = self.scene.observe(None, refresh_uia=refresh_uia).current
        while True:
            if predicate(snap):
                return True, snap
            if self.killswitch.stopped or self._clock() >= deadline:
                return False, snap
            remaining = max(0.0, deadline - self._clock())
            time.sleep(min(max(0.01, poll_interval_s), remaining))
            snap = self.scene.observe(None, refresh_uia=refresh_uia).current

    # ── Window & focus resolution ──────────────────────────────────────────────

    def _resolve_hwnd(self, target: ActionTarget | None, snap: SceneSnapshot) -> tuple[int, str]:
        if target is None:
            return snap.hwnd, ""
        if target.hwnd:
            return int(target.hwnd), ""
        if target.app or target.window_title:
            want_app = target.app.strip().lower()
            want_title = target.window_title.strip().lower()
            try:
                wins = self._list_windows_fn()
            except Exception:
                wins = []
            best: dict[str, Any] | None = None
            for w in wins:
                exe = str(w.get("exe") or "").lower()
                title = str(w.get("title") or "").lower()
                app_ok = (not want_app) or (want_app in exe or want_app in title)
                title_ok = (not want_title) or (want_title in title)
                if app_ok and title_ok:
                    if w.get("foreground"):
                        return int(w.get("hwnd") or 0), ""
                    if best is None:
                        best = w
            if best is not None:
                return int(best.get("hwnd") or 0), ""
            return 0, f"window not found for {target.app or target.window_title!r}"
        return snap.hwnd, ""

    def _ensure_focus(self, hwnd: int, snap: SceneSnapshot) -> bool:
        if not hwnd:
            return True
        if snap.hwnd == hwnd:
            return True
        if not self.live:
            return True
        try:
            return bool(self._focus_fn(hwnd))
        except Exception:
            return False

    # ── Semantic element identification & stale validation ─────────────────────

    def _resolve_target_from_table(self, target: ActionTarget) -> ActionTarget:
        """Hydrate `name`/`auto_id`/`role`/`expected_rect` when caller passes `element_id` from ElementTable."""
        if target.element_id is None or self.scene.last_table is None:
            return target
        try:
            eid = int(str(target.element_id).lstrip("#"))
        except ValueError:
            return target
        el = self.scene.last_table.get(eid)
        if not el:
            return target
        rect = (int(el["x"]), int(el["y"]), int(el["w"]), int(el["h"]))
        return ActionTarget(
            element_id=eid,
            name=target.name or str(el.get("title") or el.get("label") or ""),
            role=target.role or str(el.get("role") or ""),
            auto_id=target.auto_id or str(el.get("id") or ""),
            app=target.app,
            window_title=target.window_title,
            hwnd=target.hwnd,
            position=target.position,
            expected_rect=target.expected_rect or rect,
            prefer_left_pane=target.prefer_left_pane,
            ordinal=target.ordinal,
            rect_tolerance=target.rect_tolerance,
            observation=target.observation or self.scene.last,
        )

    def _lookup_live_elements(self, hwnd: int) -> list[dict[str, Any]] | None:
        if self._elements_provider is not None:
            return self._elements_provider(hwnd)
        return None

    def _identify_uia(
        self,
        hwnd: int,
        target: ActionTarget,
        *,
        prefer_inputs: bool = False,
    ) -> tuple[dict[str, Any] | None, bool]:
        """Return `(element_hit, is_stale)` using live UIA perception."""
        from ..local_brain import find_uia_target

        override = self._lookup_live_elements(hwnd)
        if override is None and sys.platform != "win32":
            return None, False
        query = target.name or target.auto_id
        if not query:
            return None, False
        hit = find_uia_target(
            query,
            hwnd=hwnd,
            prefer_inputs=prefer_inputs or (target.role.lower() in {"field", "text", "combobox", "axtextfield"}),
            elements_override=override,
        )
        if hit is None:
            # If caller expected a previously observed element ID/rect, absence means stale target.
            if target.element_id is not None or target.expected_rect is not None:
                return None, True
            return None, False
        roles = _roles_for(target.role)
        if roles and hit.get("role") and hit["role"] not in roles:
            # Allow AXStaticText fallback only when no strict pattern role was requested.
            if target.role.lower() not in {"text", "item", "file", "folder"}:
                return None, target.expected_rect is not None
        if target.expected_rect is not None:
            ex, ey, _ew, _eh = target.expected_rect
            hx = int(hit.get("left", hit.get("x", 0)))
            hy = int(hit.get("top", hit.get("y", 0)))
            if abs(hx - ex) > target.rect_tolerance or abs(hy - ey) > target.rect_tolerance:
                return hit, True
        return hit, False

    def _identify_ocr(self, hwnd: int, target: ActionTarget) -> dict[str, Any] | None:
        query = target.name.strip()
        if not query:
            return None
        if self._ocr_finder is not None:
            return self._ocr_finder(query, hwnd=hwnd)
        if sys.platform != "win32":
            return None
        from ..local_brain import find_ocr_target

        return find_ocr_target(query, hwnd=hwnd)

    # ── Safety gate ────────────────────────────────────────────────────────────

    def _check_safety(self, req: ActionRequest, target: ActionTarget, label: str) -> tuple[bool, str]:
        if req.kind in {"enter_text", "type_text"} and _CREDENTIAL_RE.search(f"{target.name} {target.auto_id} {label}"):
            return False, "Refused to type into a credential or password field."
        is_risky = req.risky_hint or (req.kind.lower() in _DESTRUCTIVE_KINDS) or risky(label) or risky(target.name)
        if is_risky:
            prompt = f"Allow action {req.kind!r} on {label or target.label!r}?"
            if self.on_confirm is None or not self.on_confirm(prompt):
                return False, f"Confirmation required for risky action {req.kind!r} on {label or target.label!r}."
        return True, ""

    def _highlight(self, info: dict[str, Any], label: str, *, color: str = "#2563EB") -> None:
        if self.on_highlight is None:
            return
        try:
            left = int(info.get("left", info.get("x", 0)))
            top = int(info.get("top", info.get("y", 0)))
            w = max(20, int(info.get("w", 32)))
            h = max(20, int(info.get("h", 24)))
            self.on_highlight("box", {"x": left, "y": top, "w": w, "h": h, "color": color})
            if label:
                self.on_highlight("label", {"x": left, "y": max(8, top - 24), "text": label[:28], "color": color})
        except Exception:
            pass

    # ── Pointer & keyboard primitives ──────────────────────────────────────────

    def _stop_check(self) -> bool:
        return self.killswitch.stopped

    def _pointer_act(
        self,
        req: ActionRequest,
        x: int,
        y: int,
        *,
        to_xy: tuple[int, int] | None = None,
    ) -> bool:
        if not self.live:
            return True
        k = req.kind
        if k == "hover":
            return windows_layout.glide_hover(x, y, stop_check=self._stop_check)
        if k == "scroll":
            return windows_layout.scroll_at(x, y, req.notches, stop_check=self._stop_check)
        if k == "double_click":
            return windows_layout.glide_double_click(x, y, stop_check=self._stop_check)
        if k == "right_click":
            return windows_layout.glide_right_click(x, y, stop_check=self._stop_check)
        if k == "drag_and_drop":
            if to_xy is None:
                return False
            return windows_layout.glide_drag(x, y, to_xy[0], to_xy[1], button=req.button, stop_check=self._stop_check)
        if req.count == 2:
            return windows_layout.glide_double_click(x, y, stop_check=self._stop_check)
        if req.button == "right":
            return windows_layout.glide_right_click(x, y, stop_check=self._stop_check)
        return windows_layout.glide_click_button(x, y, button=req.button, count=req.count, stop_check=self._stop_check)

    def _keyboard_act(self, req: ActionRequest) -> tuple[bool, str]:
        k = req.kind
        if k in _SHORTCUT_KEYS:
            if self.live:
                windows_layout.send_key(*_SHORTCUT_KEYS[k])
            return True, f"pressed {'+'.join(_SHORTCUT_KEYS[k])}"
        if k in {"press_keys", "shortcut"}:
            if not req.keys:
                return False, "no keys specified"
            if self.live:
                windows_layout.send_key(*req.keys)
            return True, f"pressed {'+'.join(req.keys)}"
        if k == "type_text":
            if self.live:
                ok = windows_layout.paste_text(req.text)
                if not ok:
                    windows_layout.type_text_fast(req.text)
            return True, f"typed {len(req.text)} chars"
        return False, f"unsupported keyboard kind {k!r}"

    def _uia_pattern_for_kind(self, kind: str, desired_state: bool | None) -> str:
        if kind == "toggle_checkbox":
            return "toggle"
        if kind in {"select_tab", "select_radio", "select_item"}:
            return "select"
        if kind in {"open_menu", "choose_dropdown"}:
            return "expand"
        if kind == "enter_text":
            return "set_value"
        if kind in {"click_button", "open_link", "click_element", "activate_control"}:
            return "auto"
        return "auto"

    # ── Core IDENTIFY -> VALIDATE -> EXECUTE -> OBSERVE -> VERIFY lifecycle ────

    def execute(self, req: ActionRequest, *, task_id: str | None = None) -> ActionOutcome:
        target = req.target or ActionTarget()
        tid = task_id or self.ledger.task_id or f"task_{uuid.uuid4().hex[:8]}"
        win_key = f"hwnd:{target.hwnd}" if target.hwnd else (f"app:{target.app.lower()}" if target.app else "global")
        inflight_key = f"{win_key}:{req.kind}:{target.label}:{req.text[:40]}"
        if not req.allow_duplicate and not self.locks.try_begin_inflight(inflight_key):
            out = ActionOutcome(
                action_id=0,
                task_id=tid,
                kind=req.kind,
                status="skipped_duplicate",
                ok=True,
                verified=True,
                method="none",
                reason="identical action already in flight on this window",
                elapsed_ms=0.0,
            )
            self._record_diag(out, target)
            return out
        try:
            with self.locks.lock_for(win_key):
                out = self._execute_locked(req, task_id=tid)
        except Exception as exc:
            out = ActionOutcome(
                action_id=0,
                task_id=tid,
                kind=req.kind,
                status="failed",
                ok=False,
                verified=False,
                method="none",
                reason=f"unexpected engine error: {exc}",
                elapsed_ms=0.0,
            )
        finally:
            if not req.allow_duplicate:
                self.locks.end_inflight(inflight_key)
        self._record_diag(out, target)
        return out

    def _record_diag(self, out: ActionOutcome, target: ActionTarget) -> None:
        try:
            self.diagnostics.record(
                kind="action",
                name=out.kind,
                correlation_id=out.task_id,
                task_id=out.task_id,
                action_id=str(out.action_id),
                app_id=target.app or (out.after.app_name if out.after else ""),
                method=out.method,
                status=out.status,
                verified=out.verified,
                duration_ms=out.elapsed_ms,
                attempts=out.attempts,
                reason=out.reason,
            )
        except Exception:
            pass

    def _execute_locked(self, req: ActionRequest, *, task_id: str | None = None) -> ActionOutcome:
        t0 = self._clock()
        tid = task_id or self.ledger.task_id or f"task_{uuid.uuid4().hex[:8]}"
        self.ledger.set_task_id(tid)
        target = self._resolve_target_from_table(req.target or ActionTarget())
        if req.kind in {"click_button", "open_link", "click_element", "activate_control", "select_item"}:
            synthetic_cmd = Command(
                "el_press",
                {"element": {"title": target.label, "role": target.role}},
                f"{req.kind}:{target.label}",
                0,
            )
        elif req.kind == "click" and target.position is not None:
            synthetic_cmd = Command(
                "click",
                {"x": int(target.position[0]), "y": int(target.position[1]), "button": req.button},
                f"click:{target.position[0]},{target.position[1]}",
                0,
            )
        elif req.kind == "double_click" and target.position is not None:
            synthetic_cmd = Command(
                "double",
                {"x": int(target.position[0]), "y": int(target.position[1]), "button": req.button},
                f"double:{target.position[0]},{target.position[1]}",
                0,
            )
        else:
            synthetic_cmd = Command(
                req.kind,
                {"target": target.label, "text": req.text, "keys": list(req.keys)},
                f"{req.kind}:{target.label or req.text or '+'.join(req.keys)}",
                0,
            )

        # Immediate killswitch check
        if self.killswitch.stopped:
            return ActionOutcome(
                action_id=0,
                task_id=tid,
                kind=req.kind,
                status="cancelled",
                ok=False,
                verified=False,
                method="none",
                reason=self.killswitch.reason or "cancelled by kill switch",
                elapsed_ms=0.0,
            )

        # 1. OBSERVE before state
        before = self.scene.observe(None, refresh_uia=False).current

        # Duplicate-action prevention via shared ActionLedger
        if not req.allow_duplicate:
            dup, _prev, dup_reason = self.ledger.is_duplicate(synthetic_cmd, scene=before)
            if dup:
                rec = self.ledger.begin(synthetic_cmd, task_id=tid, scene=before)
                self.ledger.mark_skipped_duplicate(rec, dup_reason)
                return ActionOutcome(
                    action_id=rec.action_id,
                    task_id=tid,
                    kind=req.kind,
                    status="skipped_duplicate",
                    ok=True,
                    verified=True,
                    method="none",
                    reason=dup_reason,
                    elapsed_ms=round((self._clock() - t0) * 1000.0, 2),
                    before=before,
                    after=before,
                )

        rec = self.ledger.begin(synthetic_cmd, task_id=tid, scene=before)
        deadline = t0 + max(0.2, float(req.timeout_s))
        # Never automatically retry non-idempotent actions (submit/send/pay/delete/etc.).
        max_attempts = 1 if is_non_idempotent(req.kind, target.label) else max(1, int(req.max_retries) + 1)
        last_status = "failed"
        last_reason = ""
        last_method = "none"
        target_info: dict[str, Any] = {}

        for attempt in range(1, max_attempts + 1):
            if self.killswitch.stopped:
                last_status, last_reason = "cancelled", self.killswitch.reason or "cancelled by kill switch"
                break
            if self._clock() >= deadline:
                last_status, last_reason = "timeout", f"action exceeded {req.timeout_s:.1f}s timeout"
                break

            # Pure keyboard action path (no target required unless app/window specified)
            if req.kind in _SHORTCUT_KEYS or req.kind in {"press_keys", "shortcut", "type_text"}:
                if req.target is not None and (target.name or target.auto_id or target.element_id is not None):
                    # Delegate targeted typing through enter_text flow so safety & UIA focus run.
                    pass
                else:
                    hwnd, win_err = self._resolve_hwnd(req.target, before)
                    if win_err:
                        last_status, last_reason = "not_found", win_err
                        break
                    if hwnd and not self._ensure_focus(hwnd, before):
                        last_status, last_reason = "failed", "could not focus target window"
                        continue
                    safe, block_msg = self._check_safety(req, target, req.text or "+".join(req.keys))
                    if not safe:
                        last_status, last_reason = "blocked_safety", block_msg
                        break
                    ok, msg = self._keyboard_act(req)
                    last_method = "keyboard"
                    if not ok:
                        last_status, last_reason = "failed", msg
                        continue
                    after = self.scene.observe(None, refresh_uia=False).current
                    verified, v_detail = self._verify(req, before, after, method=last_method, info={})
                    self.ledger.mark_executed(rec, result=msg, exec_ms=(self._clock() - t0) * 1000.0)
                    self.ledger.mark_verified(rec, passed=verified, detail=v_detail, after_scene=after)
                    dialog = after.dialog_title if after.dialog_title and after.dialog_title != before.dialog_title else ""
                    return ActionOutcome(
                        action_id=rec.action_id,
                        task_id=tid,
                        kind=req.kind,
                        status="verified" if verified else "executed_unverified",
                        ok=True,
                        verified=verified,
                        method=last_method,
                        reason=v_detail,
                        elapsed_ms=round((self._clock() - t0) * 1000.0, 2),
                        attempts=attempt,
                        before=before,
                        after=after,
                        dialog_detected=dialog,
                    )

            # Resolve & focus target window
            hwnd, win_err = self._resolve_hwnd(target, before)
            if win_err:
                last_status, last_reason = "not_found", win_err
                continue
            if hwnd and not self._ensure_focus(hwnd, before):
                last_status, last_reason = "failed", f"could not focus target window ({hwnd})"
                continue

            # Resolve drag destination when dragging between semantic targets
            to_xy = req.to_position
            if req.kind == "drag_and_drop" and to_xy is None and req.to_target is not None:
                dest_hit, dest_stale = self._identify_uia(hwnd, self._resolve_target_from_table(req.to_target))
                if dest_hit and not dest_stale:
                    to_xy = _center_of(dest_hit)
                elif req.to_target.position is not None:
                    to_xy = req.to_target.position
                if to_xy is None:
                    last_status, last_reason = "not_found", f"drag destination {req.to_target.label!r} not found"
                    break

            # Semantic global scroll (no element specified)
            if req.kind == "scroll" and not (target.name or target.auto_id or target.position):
                if self.live:
                    windows_layout.scroll_wheel(req.notches)
                after = self.scene.observe(None, refresh_uia=False).current
                self.ledger.mark_executed(rec, result=f"scroll {req.notches}", exec_ms=(self._clock() - t0) * 1000.0)
                self.ledger.mark_verified(rec, passed=True, detail=f"scrolled {req.notches} notches", after_scene=after)
                return ActionOutcome(
                    action_id=rec.action_id,
                    task_id=tid,
                    kind=req.kind,
                    status="verified",
                    ok=True,
                    verified=True,
                    method="keyboard",
                    reason=f"scrolled {req.notches} notches",
                    elapsed_ms=round((self._clock() - t0) * 1000.0, 2),
                    attempts=attempt,
                    before=before,
                    after=after,
                )

            # Safety pre-check before touching UI elements
            safe, block_msg = self._check_safety(req, target, target.label)
            if not safe:
                last_status, last_reason = "blocked_safety", block_msg
                break

            # ── PRIORITY 1: UI Automation control pattern ──────────────────────
            want_pattern = req.kind in {
                "click_button",
                "open_link",
                "select_tab",
                "choose_dropdown",
                "toggle_checkbox",
                "select_radio",
                "enter_text",
                "open_menu",
                "select_item",
                "activate_control",
                "click_element",
            }
            if want_pattern and (target.name or target.auto_id) and hwnd:
                pat_action = self._uia_pattern_for_kind(req.kind, req.desired_state)
                roles = _roles_for(target.role)
                try:
                    uia_res = self._uia_invoker(
                        hwnd,
                        title=target.name,
                        auto_id=target.auto_id,
                        roles=roles,
                        prefer_left_pane=target.prefer_left_pane,
                        action=pat_action,
                        value=req.text if req.kind == "enter_text" else None,
                        expected_rect=target.expected_rect,
                        rect_tolerance=target.rect_tolerance,
                    )
                except Exception:
                    uia_res = None

                if isinstance(uia_res, dict):
                    if uia_res.get("stale"):
                        last_status, last_reason = "stale_target", f"element {target.label!r} moved since last observation"
                        target_info = uia_res
                        continue
                    # Re-check safety against actual discovered UIA title
                    safe2, block2 = self._check_safety(req, target, str(uia_res.get("title") or ""))
                    if not safe2:
                        last_status, last_reason = "blocked_safety", block2
                        target_info = uia_res
                        break
                    if uia_res.get("invoked"):
                        target_info = uia_res
                        last_method = "uia_pattern"
                        self._highlight(uia_res, str(uia_res.get("title") or target.label))
                        # For dropdown selection with `option`, pick the child option after expanding
                        if req.kind == "choose_dropdown" and req.option:
                            opt_res = self._uia_invoker(
                                hwnd,
                                title=req.option,
                                roles={"AXListItem", "AXMenuItem", "AXStaticText"},
                                action="select",
                            )
                            if not (isinstance(opt_res, dict) and opt_res.get("invoked")):
                                last_status, last_reason = "failed", f"dropdown expanded but option {req.option!r} not found"
                                continue
                            target_info = opt_res
                        # Check desired checkbox state; toggle back once only if needed
                        if req.kind == "toggle_checkbox" and req.desired_state is not None:
                            cur_ts = str(uia_res.get("toggle_state") or "")
                            if cur_ts in {"on", "off"} and not _is_toggle_satisfied(req.desired_state, cur_ts):
                                uia_res2 = self._uia_invoker(
                                    hwnd,
                                    title=str(uia_res.get("title") or target.name),
                                    auto_id=str(uia_res.get("id") or target.auto_id),
                                    roles=roles,
                                    action="toggle",
                                )
                                if isinstance(uia_res2, dict):
                                    target_info = uia_res2
                        after = self.scene.observe(None, refresh_uia=False).current
                        verified, v_detail = self._verify(req, before, after, method=last_method, info=target_info)
                        self.ledger.mark_executed(rec, result=v_detail, exec_ms=(self._clock() - t0) * 1000.0)
                        self.ledger.mark_verified(rec, passed=verified, detail=v_detail, after_scene=after)
                        dialog = after.dialog_title if after.dialog_title and after.dialog_title != before.dialog_title else ""
                        return ActionOutcome(
                            action_id=rec.action_id,
                            task_id=tid,
                            kind=req.kind,
                            status="verified" if verified else "executed_unverified",
                            ok=True,
                            verified=verified,
                            method=last_method,
                            reason=v_detail,
                            elapsed_ms=round((self._clock() - t0) * 1000.0, 2),
                            attempts=attempt,
                            target_info=target_info,
                            before=before,
                            after=after,
                            dialog_detected=dialog,
                        )

            # ── PRIORITY 2: UI Automation element interaction (refreshed bounds) ─
            hit, is_stale = self._identify_uia(hwnd, target, prefer_inputs=(req.kind == "enter_text"))
            if is_stale:
                last_status = "stale_target"
                last_reason = f"element {target.label!r} disappeared or moved since last observation"
                if hit:
                    target_info = hit
                continue
            if hit is not None:
                safe2, block2 = self._check_safety(req, target, str(hit.get("label") or ""))
                if not safe2:
                    last_status, last_reason = "blocked_safety", block2
                    target_info = hit
                    break
                pt = _center_of(hit)
                if pt is not None:
                    self._highlight(hit, str(hit.get("label") or target.label))
                    ok = self._pointer_act(req, pt[0], pt[1], to_xy=to_xy)
                    if ok and req.kind == "enter_text" and req.text:
                        if self.live:
                            ok = windows_layout.paste_text(req.text)
                    if ok:
                        target_info = hit
                        last_method = "uia_element"
                        after = self.scene.observe(None, refresh_uia=False).current
                        verified, v_detail = self._verify(req, before, after, method=last_method, info=target_info)
                        self.ledger.mark_executed(rec, result=v_detail, exec_ms=(self._clock() - t0) * 1000.0)
                        self.ledger.mark_verified(rec, passed=verified, detail=v_detail, after_scene=after)
                        dialog = after.dialog_title if after.dialog_title and after.dialog_title != before.dialog_title else ""
                        return ActionOutcome(
                            action_id=rec.action_id,
                            task_id=tid,
                            kind=req.kind,
                            status="verified" if verified else "executed_unverified",
                            ok=True,
                            verified=verified,
                            method=last_method,
                            reason=v_detail,
                            elapsed_ms=round((self._clock() - t0) * 1000.0, 2),
                            attempts=attempt,
                            target_info=target_info,
                            before=before,
                            after=after,
                            dialog_detected=dialog,
                        )
                    last_status, last_reason = "failed", f"pointer interaction failed on {target.label!r}"
                    continue

            # ── PRIORITY 3: Keyboard navigation fallback ───────────────────────
            if req.keys:
                ok, msg = self._keyboard_act(req)
                if ok:
                    last_method = "keyboard"
                    after = self.scene.observe(None, refresh_uia=False).current
                    verified, v_detail = self._verify(req, before, after, method=last_method, info={})
                    self.ledger.mark_executed(rec, result=msg, exec_ms=(self._clock() - t0) * 1000.0)
                    self.ledger.mark_verified(rec, passed=verified, detail=v_detail, after_scene=after)
                    return ActionOutcome(
                        action_id=rec.action_id,
                        task_id=tid,
                        kind=req.kind,
                        status="verified" if verified else "executed_unverified",
                        ok=True,
                        verified=verified,
                        method=last_method,
                        reason=v_detail,
                        elapsed_ms=round((self._clock() - t0) * 1000.0, 2),
                        attempts=attempt,
                        before=before,
                        after=after,
                    )

            # ── PRIORITY 4: OCR text target identification ─────────────────────
            if req.allow_ocr and target.name:
                ocr_hit = self._identify_ocr(hwnd, target)
                if ocr_hit is not None:
                    safe3, block3 = self._check_safety(req, target, str(ocr_hit.get("label") or ""))
                    if not safe3:
                        last_status, last_reason = "blocked_safety", block3
                        break
                    pt = _center_of(ocr_hit)
                    if pt is not None:
                        self._highlight(ocr_hit, str(ocr_hit.get("label") or target.label))
                        ok = self._pointer_act(req, pt[0], pt[1], to_xy=to_xy)
                        if ok and req.kind == "enter_text" and req.text and self.live:
                            ok = windows_layout.paste_text(req.text)
                        if ok:
                            target_info = ocr_hit
                            last_method = "ocr"
                            after = self.scene.observe(None, refresh_uia=False).current
                            verified, v_detail = self._verify(req, before, after, method=last_method, info=target_info)
                            self.ledger.mark_executed(rec, result=v_detail, exec_ms=(self._clock() - t0) * 1000.0)
                            self.ledger.mark_verified(rec, passed=verified, detail=v_detail, after_scene=after)
                            dialog = after.dialog_title if after.dialog_title and after.dialog_title != before.dialog_title else ""
                            return ActionOutcome(
                                action_id=rec.action_id,
                                task_id=tid,
                                kind=req.kind,
                                status="verified" if verified else "executed_unverified",
                                ok=True,
                                verified=verified,
                                method=last_method,
                                reason=v_detail,
                                elapsed_ms=round((self._clock() - t0) * 1000.0, 2),
                                attempts=attempt,
                                target_info=target_info,
                                before=before,
                                after=after,
                                dialog_detected=dialog,
                            )

            # ── PRIORITY 5: Coordinate-based interaction (last resort) ─────────
            if req.allow_coordinates and target.position is not None:
                px, py = int(target.position[0]), int(target.position[1])
                ok = self._pointer_act(req, px, py, to_xy=to_xy)
                if ok and req.kind == "enter_text" and req.text and self.live:
                    ok = windows_layout.paste_text(req.text)
                if ok:
                    target_info = {"x": px, "y": py, "via": "coordinates"}
                    last_method = "coordinates"
                    after = self.scene.observe(None, refresh_uia=False).current
                    verified, v_detail = self._verify(req, before, after, method=last_method, info=target_info)
                    self.ledger.mark_executed(rec, result=v_detail, exec_ms=(self._clock() - t0) * 1000.0)
                    self.ledger.mark_verified(rec, passed=verified, detail=v_detail, after_scene=after)
                    dialog = after.dialog_title if after.dialog_title and after.dialog_title != before.dialog_title else ""
                    return ActionOutcome(
                        action_id=rec.action_id,
                        task_id=tid,
                        kind=req.kind,
                        status="verified" if verified else "executed_unverified",
                        ok=True,
                        verified=verified,
                        method=last_method,
                        reason=v_detail,
                        elapsed_ms=round((self._clock() - t0) * 1000.0, 2),
                        attempts=attempt,
                        target_info=target_info,
                        before=before,
                        after=after,
                        dialog_detected=dialog,
                    )
                last_status, last_reason = "failed", f"coordinate action failed at ({px}, {py})"
                continue

            last_status, last_reason = "not_found", f"could not locate target {target.label!r} via UIA, OCR, or coordinates"

        elapsed = round((self._clock() - t0) * 1000.0, 2)
        self.ledger.mark_executed(rec, result=last_reason, exec_ms=elapsed, error=last_reason or last_status)
        return ActionOutcome(
            action_id=rec.action_id,
            task_id=tid,
            kind=req.kind,
            status=last_status,
            ok=False,
            verified=False,
            method=last_method,
            reason=last_reason,
            elapsed_ms=elapsed,
            attempts=min(max_attempts, attempt if "attempt" in locals() else 1),
            target_info=target_info,
            before=before,
            after=self.scene.last,
        )

    def _verify(
        self,
        req: ActionRequest,
        before: SceneSnapshot,
        after: SceneSnapshot,
        *,
        method: str,
        info: dict[str, Any],
    ) -> tuple[bool, str]:
        if req.verify is not None:
            return req.verify(before, after)
        if req.kind == "toggle_checkbox" and req.desired_state is not None and info.get("toggle_state"):
            ok = _is_toggle_satisfied(req.desired_state, str(info["toggle_state"]))
            return ok, f"checkbox toggle_state={info['toggle_state']} (via {method})"
        if req.kind == "enter_text" and req.text and info.get("value"):
            ok = req.text.strip().lower() in str(info["value"]).strip().lower()
            return ok, f"field value updated (via {method})" if ok else f"field value mismatch: {info['value']!r}"
        if after.dialog_title and after.dialog_title != before.dialog_title:
            return True, f"dialog opened: {after.dialog_title!r} (via {method})"
        if (
            after.hwnd != before.hwnd
            or after.window_title != before.window_title
            or after.current_path != before.current_path
            or after.focused_name != before.focused_name
            or (after.elements_hash and after.elements_hash != before.elements_hash)
        ):
            return True, f"UI state changed (via {method})"
        if method in {"uia_pattern", "uia_element", "ocr", "keyboard"}:
            return True, f"executed via {method}"
        return False, f"no observable state change after {req.kind} (via {method})"

    # ── Multi-step dependent execution ─────────────────────────────────────────

    def run_sequence(
        self,
        steps: Sequence[ActionStep],
        *,
        task_id: str | None = None,
        stop_on_failure: bool = True,
    ) -> SequenceOutcome:
        tid = task_id or f"seq_{uuid.uuid4().hex[:8]}"
        outcomes: list[ActionOutcome] = []
        for idx, step in enumerate(steps, 1):
            if self.killswitch.stopped:
                return SequenceOutcome(
                    task_id=tid,
                    ok=False,
                    completed_steps=len(outcomes),
                    total_steps=len(steps),
                    outcomes=tuple(outcomes),
                    stopped_reason=self.killswitch.reason or "cancelled by kill switch",
                )
            out = self.execute(step.request, task_id=tid)
            outcomes.append(out)
            if not out.ok and stop_on_failure:
                return SequenceOutcome(
                    task_id=tid,
                    ok=False,
                    completed_steps=idx - 1,
                    total_steps=len(steps),
                    outcomes=tuple(outcomes),
                    stopped_reason=out.reason or out.status,
                )
            if step.wait_until is not None and out.ok:
                waited_ok, _snap = self.wait_for_condition(
                    step.wait_until,
                    timeout_s=step.wait_timeout_s,
                    poll_interval_s=step.poll_interval_s,
                )
                if not waited_ok and stop_on_failure:
                    return SequenceOutcome(
                        task_id=tid,
                        ok=False,
                        completed_steps=idx,
                        total_steps=len(steps),
                        outcomes=tuple(outcomes),
                        stopped_reason=f"condition timeout after step {idx} ({step.description or step.request.kind})",
                    )
        return SequenceOutcome(
            task_id=tid,
            ok=all(o.ok for o in outcomes),
            completed_steps=sum(1 for o in outcomes if o.ok),
            total_steps=len(steps),
            outcomes=tuple(outcomes),
        )

    # ── Reusable Mouse helpers ─────────────────────────────────────────────────

    def click(self, target: ActionTarget, **kw: Any) -> ActionOutcome:
        return self.execute(ActionRequest(kind="click", target=target, **kw))

    def double_click(self, target: ActionTarget, **kw: Any) -> ActionOutcome:
        return self.execute(ActionRequest(kind="double_click", target=target, count=2, **kw))

    def right_click(self, target: ActionTarget, **kw: Any) -> ActionOutcome:
        return self.execute(ActionRequest(kind="right_click", target=target, button="right", **kw))

    def hover(self, target: ActionTarget, **kw: Any) -> ActionOutcome:
        return self.execute(ActionRequest(kind="hover", target=target, **kw))

    def scroll(self, notches: int, target: ActionTarget | None = None, **kw: Any) -> ActionOutcome:
        return self.execute(ActionRequest(kind="scroll", target=target, notches=notches, allow_duplicate=True, **kw))

    def drag_and_drop(
        self,
        source: ActionTarget,
        dest: ActionTarget | tuple[int, int],
        **kw: Any,
    ) -> ActionOutcome:
        if isinstance(dest, tuple):
            return self.execute(ActionRequest(kind="drag_and_drop", target=source, to_position=dest, **kw))
        return self.execute(ActionRequest(kind="drag_and_drop", target=source, to_target=dest, **kw))

    def click_element(self, target: ActionTarget, **kw: Any) -> ActionOutcome:
        return self.execute(ActionRequest(kind="click_element", target=target, **kw))

    # ── Reusable Keyboard helpers ──────────────────────────────────────────────

    def type_text(self, text: str, target: ActionTarget | None = None, **kw: Any) -> ActionOutcome:
        if target is not None and (target.name or target.auto_id or target.element_id is not None):
            return self.enter_text(target, text, **kw)
        return self.execute(ActionRequest(kind="type_text", target=target, text=text, allow_duplicate=True, **kw))

    def press_keys(self, *keys: str, target: ActionTarget | None = None, **kw: Any) -> ActionOutcome:
        return self.execute(ActionRequest(kind="press_keys", target=target, keys=tuple(keys), allow_duplicate=True, **kw))

    def select_all(self, **kw: Any) -> ActionOutcome:
        return self.execute(ActionRequest(kind="select_all", allow_duplicate=True, **kw))

    def copy(self, **kw: Any) -> ActionOutcome:
        return self.execute(ActionRequest(kind="copy", allow_duplicate=True, **kw))

    def paste(self, **kw: Any) -> ActionOutcome:
        return self.execute(ActionRequest(kind="paste", allow_duplicate=True, **kw))

    def cut(self, **kw: Any) -> ActionOutcome:
        return self.execute(ActionRequest(kind="cut", allow_duplicate=True, **kw))

    def undo(self, **kw: Any) -> ActionOutcome:
        return self.execute(ActionRequest(kind="undo", allow_duplicate=True, **kw))

    def redo(self, **kw: Any) -> ActionOutcome:
        return self.execute(ActionRequest(kind="redo", allow_duplicate=True, **kw))

    def next_field(self, **kw: Any) -> ActionOutcome:
        return self.execute(ActionRequest(kind="next_field", allow_duplicate=True, **kw))

    def prev_field(self, **kw: Any) -> ActionOutcome:
        return self.execute(ActionRequest(kind="prev_field", allow_duplicate=True, **kw))

    def shortcut(self, *keys: str, **kw: Any) -> ActionOutcome:
        return self.execute(ActionRequest(kind="shortcut", keys=tuple(keys), allow_duplicate=True, **kw))

    # ── Reusable UI Element helpers ────────────────────────────────────────────

    def click_button(self, name: str, **target_kw: Any) -> ActionOutcome:
        return self.execute(ActionRequest(kind="click_button", target=ActionTarget(name=name, role="button", **target_kw)))

    def open_link(self, name: str, **target_kw: Any) -> ActionOutcome:
        return self.execute(ActionRequest(kind="open_link", target=ActionTarget(name=name, role="link", **target_kw)))

    def select_tab(self, name: str, **target_kw: Any) -> ActionOutcome:
        return self.execute(ActionRequest(kind="select_tab", target=ActionTarget(name=name, role="tab", **target_kw)))

    def choose_dropdown(self, name: str, option: str, **target_kw: Any) -> ActionOutcome:
        return self.execute(
            ActionRequest(kind="choose_dropdown", target=ActionTarget(name=name, role="dropdown", **target_kw), option=option)
        )

    def toggle_checkbox(self, name: str, desired_state: bool | None = None, **target_kw: Any) -> ActionOutcome:
        return self.execute(
            ActionRequest(
                kind="toggle_checkbox",
                target=ActionTarget(name=name, role="checkbox", **target_kw),
                desired_state=desired_state,
            )
        )

    def select_radio(self, name: str, **target_kw: Any) -> ActionOutcome:
        return self.execute(ActionRequest(kind="select_radio", target=ActionTarget(name=name, role="radio", **target_kw)))

    def enter_text(self, target: ActionTarget, text: str, **kw: Any) -> ActionOutcome:
        return self.execute(ActionRequest(kind="enter_text", target=target, text=text, **kw))

    def open_menu(self, name: str, **target_kw: Any) -> ActionOutcome:
        return self.execute(ActionRequest(kind="open_menu", target=ActionTarget(name=name, role="menu", **target_kw)))

    def select_item(self, name: str, **target_kw: Any) -> ActionOutcome:
        return self.execute(ActionRequest(kind="select_item", target=ActionTarget(name=name, role="item", **target_kw)))

    def activate_control(self, target: ActionTarget, **kw: Any) -> ActionOutcome:
        return self.execute(ActionRequest(kind="activate_control", target=target, **kw))
