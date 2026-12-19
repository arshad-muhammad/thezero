"""Action execution ledger, state-aware duplicate prevention, and verification metrics."""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from ..commands import Command

_FOLDER_ALIASES: dict[str, str] = {
    "download": "downloads",
    "downloads": "downloads",
    "picture": "pictures",
    "pictures": "pictures",
    "photos": "pictures",
    "document": "documents",
    "documents": "documents",
    "desktop": "desktop",
    "music": "music",
    "video": "videos",
    "videos": "videos",
}

_APP_CANONICAL: dict[str, str] = {
    "google chrome": "chrome",
    "chrome.exe": "chrome",
    "chrome": "chrome",
    "microsoft edge": "edge",
    "msedge.exe": "edge",
    "edge": "edge",
    "file explorer": "explorer",
    "explorer.exe": "explorer",
    "windows explorer": "explorer",
    "explorer": "explorer",
    "notepad.exe": "notepad",
    "notepad": "notepad",
    "visual studio code": "code",
    "code.exe": "code",
    "vs code": "code",
}


def canonical_app_name(name: str) -> str:
    low = (name or "").strip().lower().removesuffix(".exe").removesuffix(".app").strip()
    return _APP_CANONICAL.get(low, _APP_CANONICAL.get((name or "").strip().lower(), low))


def canonical_folder_name(target: str) -> str:
    raw = (target or "").strip().strip('"').strip("'")
    low = raw.lower()
    if low in _FOLDER_ALIASES:
        return _FOLDER_ALIASES[low]
    try:
        p = Path(raw)
        if p.name:
            return _FOLDER_ALIASES.get(p.name.lower(), str(p).lower().rstrip("\\/"))
    except Exception:
        pass
    return low


def canonicalize_command(cmd: Command) -> tuple[str, str]:
    """Return `(operation_key, expected_target)` for ledger & duplicate checks."""
    v = cmd.verb
    if v == "open":
        raw = str(cmd.args.get("text") or cmd.args.get("target") or "").strip()
        low = raw.lower()
        if low in _FOLDER_ALIASES or "\\" in raw or "/" in raw and not low.startswith(("http://", "https://")):
            folder = canonical_folder_name(raw)
            return f"open_folder:{folder}", raw
        return f"open_app:{canonical_app_name(raw) or low}", raw
    if v in {"el_press", "el_type", "el_focus"}:
        el = cmd.args.get("element") or {}
        label = str(el.get("title") or el.get("id") or el.get("role") or cmd.args.get("n") or "").strip().lower()
        return f"{v}:{label}", label
    if v in {"click", "double"}:
        x, y = cmd.args.get("x"), cmd.args.get("y")
        btn = cmd.args.get("button", "left")
        # Bucket coordinates slightly (~4px) to catch tiny-jitter duplicate clicks on same element/state.
        bx = int(x) // 4 if isinstance(x, int) else 0
        by = int(y) // 4 if isinstance(y, int) else 0
        return f"{v}:{btn}:{bx},{by}", ""
    if v == "press":
        keys = "+".join(cmd.args.get("keys") or [])
        return f"press:{keys}", ""
    return cmd.as_written, ""


def _scene_state_token(scene: Any | None) -> str:
    if scene is None:
        return ""
    return "|".join(
        [
            str(getattr(scene, "hwnd", 0) or 0),
            canonical_app_name(str(getattr(scene, "app_name", "") or "")),
            str(getattr(scene, "window_title", "") or "").strip().lower()[:80],
            str(getattr(scene, "current_path", "") or "").strip().lower(),
            str(getattr(scene, "elements_hash", "") or ""),
        ]
    )


def _scene_already_at_target(op_key: str, expected_target: str, scene: Any | None) -> str | None:
    if scene is None:
        return None
    app_c = canonical_app_name(str(getattr(scene, "app_name", "") or ""))
    title = str(getattr(scene, "window_title", "") or "").strip()
    title_low = title.lower()
    cur_path = str(getattr(scene, "current_path", "") or "").strip().lower()

    if op_key.startswith("open_folder:"):
        folder = op_key.split(":", 1)[1]
        if app_c == "explorer":
            if cur_path and (cur_path.endswith(folder) or Path(cur_path).name.lower() == folder):
                return f"Explorer is already showing {title or cur_path}"
            if folder and (title_low == folder or f"\\{folder}" in title_low or title_low.startswith(f"{folder} -")):
                return f"Explorer is already at {title}"
    elif op_key.startswith("open_app:"):
        wanted = op_key.split(":", 1)[1]
        if wanted and app_c and (wanted == app_c or wanted in app_c or app_c in wanted):
            # Chrome profile chooser still needs selection — don't treat it as finished browser launch.
            if "who's using chrome" in title_low or "profile" in title_low and "choose" in title_low:
                return None
            return f"{getattr(scene, 'app_name', '') or wanted} is already open in front"
    return None


@dataclass
class ActionRecord:
    task_id: str
    action_id: int
    operation: str
    canonical_key: str
    expected_target: str = ""
    target_app: str = ""
    target_window: str = ""
    target_hwnd: int = 0
    state_token: str = ""
    frame_seq: int | None = None
    ring_changes: int | None = None
    execution_status: str = "pending"  # pending | executed | skipped_duplicate | failed
    verification_status: str = "pending"  # pending | passed | failed | not_applicable
    verification_detail: str = ""
    diagnosis: str = ""
    retry_count: int = 0
    max_retries: int = 2
    result: str = ""
    exec_ms: float = 0.0
    verify_ms: float = 0.0
    created_t: float = field(default_factory=time.monotonic)
    updated_t: float = field(default_factory=time.monotonic)

    def format_line(self) -> str:
        ver = self.verification_status
        tail = f" · {self.verification_detail}" if self.verification_detail else ""
        return f"#{self.action_id} {self.operation} [{self.execution_status}/{ver}{tail}]"


class ActionLedger:
    """State-aware action ledger preventing duplicate launches, folder opens, and redundant clicks."""

    MAX_RECORDS = 200

    def __init__(self, *, task_id: str = "session") -> None:
        self.task_id = task_id
        self._seq = 0
        self.records: list[ActionRecord] = []
        self._failures_by_key: dict[str, int] = {}
        self._duplicates_prevented = 0
        self._recoveries_succeeded = 0
        self._recoveries_failed = 0

    def set_task_id(self, task_id: str) -> None:
        self.task_id = task_id

    def is_duplicate(
        self,
        cmd: Command,
        *,
        scene: Any | None = None,
        ignore_same_screen_clicks: bool = False,
        frame_seq: int | None = None,
        ring_changes: int | None = None,
    ) -> tuple[bool, ActionRecord | None, str]:
        """Return `(True, prev_record, reason)` when this action would redundantly repeat verified state."""
        op_key, target = canonicalize_command(cmd)
        # 1. Check live scene directly for idempotent open/folder targets.
        already = _scene_already_at_target(op_key, target, scene)
        if already:
            prev = self._last_verified(op_key)
            return True, prev, already

        # 2. Check ledger for identical verified action in unchanged window/screen state.
        cur_state = _scene_state_token(scene)
        has_real_window = scene is not None and (
            int(getattr(scene, "hwnd", 0) or 0) > 0
            or bool(getattr(scene, "app_name", ""))
            or bool(getattr(scene, "window_title", ""))
            or bool(getattr(scene, "elements_hash", ""))
        )
        prev = self._last_verified(op_key)
        if prev is not None and prev.verification_status == "passed":
            if op_key.startswith(("open_app:", "open_folder:")) and prev.state_token == cur_state:
                return True, prev, f"already completed {prev.operation}"
            visually_changed = (
                (ring_changes is not None and prev.ring_changes is not None and ring_changes != prev.ring_changes)
                or (frame_seq is not None and prev.frame_seq is not None and frame_seq != prev.frame_seq)
            )
            if (
                not ignore_same_screen_clicks
                and not visually_changed
                and has_real_window
                and op_key.startswith(("el_press:", "click:", "double:"))
                and prev.state_token == cur_state
                and (time.monotonic() - prev.updated_t) < 30.0
            ):
                return True, prev, f"already clicked {prev.operation} on this unchanged screen"
        return False, None, ""

    def _last_verified(self, op_key: str) -> ActionRecord | None:
        for rec in reversed(self.records):
            if rec.canonical_key == op_key and rec.execution_status == "executed":
                return rec
        return None

    def retries_for(self, canonical_key: str) -> int:
        return self._failures_by_key.get(canonical_key, 0)

    def can_retry(self, cmd_or_key: Command | str, *, max_retries: int = 2) -> bool:
        key = cmd_or_key if isinstance(cmd_or_key, str) else canonicalize_command(cmd_or_key)[0]
        return self._failures_by_key.get(key, 0) <= max_retries

    def begin(
        self,
        cmd: Command,
        *,
        task_id: str | None = None,
        scene: Any | None = None,
        max_retries: int = 2,
        frame_seq: int | None = None,
        ring_changes: int | None = None,
    ) -> ActionRecord:
        self._seq += 1
        op_key, target = canonicalize_command(cmd)
        rec = ActionRecord(
            task_id=task_id or self.task_id,
            action_id=self._seq,
            operation=cmd.as_written,
            canonical_key=op_key,
            expected_target=target,
            target_app=str(getattr(scene, "app_name", "") or ""),
            target_window=str(getattr(scene, "window_title", "") or ""),
            target_hwnd=int(getattr(scene, "hwnd", 0) or 0),
            state_token=_scene_state_token(scene),
            frame_seq=frame_seq,
            ring_changes=ring_changes,
            retry_count=self._failures_by_key.get(op_key, 0),
            max_retries=max_retries,
        )
        self.records.append(rec)
        if len(self.records) > self.MAX_RECORDS:
            del self.records[: len(self.records) - self.MAX_RECORDS]
        return rec

    def mark_skipped_duplicate(self, rec: ActionRecord, reason: str) -> None:
        rec.execution_status = "skipped_duplicate"
        rec.verification_status = "passed"
        rec.verification_detail = reason
        rec.result = reason
        rec.updated_t = time.monotonic()
        self._duplicates_prevented += 1

    def mark_executed(
        self,
        rec: ActionRecord,
        *,
        result: str = "",
        exec_ms: float = 0.0,
        error: str | None = None,
    ) -> None:
        rec.exec_ms = round(max(0.0, exec_ms), 2)
        rec.result = error or result or "ok"
        rec.execution_status = "failed" if error else "executed"
        if error:
            rec.verification_status = "failed"
            rec.verification_detail = error
            self._failures_by_key[rec.canonical_key] = self._failures_by_key.get(rec.canonical_key, 0) + 1
        rec.updated_t = time.monotonic()

    def mark_verified(
        self,
        rec: ActionRecord,
        *,
        passed: bool,
        detail: str,
        verify_ms: float = 0.0,
        diagnosis: str = "",
        after_scene: Any | None = None,
    ) -> None:
        rec.verify_ms = round(max(0.0, verify_ms), 2)
        rec.verification_status = "passed" if passed else "failed"
        rec.verification_detail = detail
        rec.diagnosis = diagnosis
        if after_scene is not None:
            rec.target_app = str(getattr(after_scene, "app_name", "") or rec.target_app)
            rec.target_window = str(getattr(after_scene, "window_title", "") or rec.target_window)
            rec.target_hwnd = int(getattr(after_scene, "hwnd", 0) or rec.target_hwnd)
            rec.state_token = _scene_state_token(after_scene)
        if passed:
            if rec.retry_count > 0 or self._failures_by_key.get(rec.canonical_key, 0) > 0:
                self._recoveries_succeeded += 1
            self._failures_by_key.pop(rec.canonical_key, None)
        else:
            if rec.retry_count > 0:
                self._recoveries_failed += 1
            self._failures_by_key[rec.canonical_key] = self._failures_by_key.get(rec.canonical_key, 0) + 1
        rec.updated_t = time.monotonic()

    def recent_summary(self, limit: int = 8) -> str:
        if not self.records:
            return ""
        return "\n".join(r.format_line() for r in self.records[-limit:])

    def metrics(self) -> dict[str, Any]:
        total = len(self.records)
        executed = sum(1 for r in self.records if r.execution_status == "executed")
        passed = sum(1 for r in self.records if r.execution_status == "executed" and r.verification_status == "passed")
        failed = sum(1 for r in self.records if r.verification_status == "failed")
        exec_times = [r.exec_ms for r in self.records if r.exec_ms > 0]
        ver_times = [r.verify_ms for r in self.records if r.verify_ms > 0]
        rec_attempts = self._recoveries_succeeded + self._recoveries_failed
        return {
            "total_actions": total,
            "executed": executed,
            "verified_passed": passed,
            "verified_failed": failed,
            "duplicates_prevented": self._duplicates_prevented,
            "duplicate_prevented_rate": round(self._duplicates_prevented / max(1, total), 3),
            "recoveries_succeeded": self._recoveries_succeeded,
            "recovery_success_rate": round(self._recoveries_succeeded / max(1, rec_attempts), 3) if rec_attempts else 1.0,
            "avg_exec_ms": round(sum(exec_times) / max(1, len(exec_times)), 2) if exec_times else 0.0,
            "avg_verify_ms": round(sum(ver_times) / max(1, len(ver_times)), 2) if ver_times else 0.0,
        }
