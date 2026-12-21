"""Phase 3: Persistent Context Manager, Reference Resolver, and Task State Model.

Integrates with existing TheZero modules without rebuilding them:
- Wraps `context_tracker.ActionHistory` for rolling action/undo history.
- Consumes `capture.scene.SceneSnapshot` updates for automatic window/app/path invalidation.
- Provides deterministic pronoun/ordinal/deictic reference resolution with ambiguity checks.
- Tracks multi-step `TaskState` with dependencies, corrections, pause/resume, and cancellation.

Privacy: bounded short-term operational state only. Never stores raw screenshots or
credential/password values.
"""

from __future__ import annotations

import re
import time
import uuid
from collections import deque
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .capture.scene import SceneSnapshot
from .context_tracker import ActionHistory

_ORDINAL_WORDS: dict[str, int] = {
    "first": 1,
    "1st": 1,
    "top": 1,
    "second": 2,
    "2nd": 2,
    "third": 3,
    "3rd": 3,
    "fourth": 4,
    "4th": 4,
    "fifth": 5,
    "5th": 5,
    "sixth": 6,
    "6th": 6,
    "last": -1,
}

_ORDINAL_NAMES: dict[int, str] = {
    1: "first",
    2: "second",
    3: "third",
    4: "fourth",
    5: "fifth",
    6: "sixth",
}

_CREDENTIAL_RE = re.compile(
    r"\b(?:pass(?:word|code|phrase)|pin|cvv|cvc|otp|2fa|token|secret|api\s*key|card\s*number|ssn)\b",
    re.I,
)

_CANCEL_RE = re.compile(
    r"^(?:stop(?:\s+it)?|cancel(?:\s+that|\s+the\s+task)?|abort|never\s*mind|don'?t\s+continue|stop\.?\s*don'?t\s+continue)[.!?]*$",
    re.I,
)
_INTERRUPT_RE = re.compile(r"^(?:pause|wait(?:\s+a\s+moment|\s+a\s+second)?|hold\s+on)[.!?]*$", re.I)
_RESUME_RE = re.compile(
    r"^(?:resume|continue|keep\s+going|go\s+ahead|pick\s+up\s+where\s+(?:you|we)\s+left\s+off)[.!?]*$",
    re.I,
)
_CLARIFY_RE = re.compile(r"^(?:which\s+one|what\s+do\s+you\s+mean|repeat\s+that|say\s+that\s+again)[.!?]*$", re.I)
_CORRECTION_RE = re.compile(
    r"^(?:actually|no,?\s+|wait,?\s+no,?\s+|not\s+that\s+one,?\s*|use\s+(?P<app>firefox|chrome|edge|notepad|vs\s*code)\s+instead|do\s+it\s+in\s+the\s+current\s+window)",
    re.I,
)
_INSTEAD_APP_RE = re.compile(r"\buse\s+(firefox|chrome|edge|brave|notepad|vs\s*code)\s+instead\b", re.I)
_ORD_REF_RE = re.compile(
    r"\b(?:the\s+)?(?P<ord>first|1st|top|second|2nd|third|3rd|fourth|4th|fifth|5th|sixth|6th|last|next|previous)\s+"
    r"(?P<noun>one|result|link|item|file|folder|tab|button|window|option)\b",
    re.I,
)
_COLOR_BUTTON_RE = re.compile(r"\bthe\s+(blue|red|green|black|white|grey|gray|orange|yellow)\s+button\b", re.I)
_REPEAT_NEXT_RE = re.compile(
    r"\bdo\s+the\s+same(?:\s+thing)?(?:\s+for\s+the\s+(?P<which>next|second|third|fourth|last)\s+(?:one|file|item|folder|tab))?\b",
    re.I,
)
_MOVE_PRONOUN_RE = re.compile(
    r"^(?:please\s+)?move\s+(?:it|that|this|that\s+file|this\s+file|the\s+selected\s+(?:item|file))\s+to\s+(?P<dest>[a-zA-Z0-9 _\-\\/:.]+?)[.!?]*$",
    re.I,
)
_COPY_LINK_RE = re.compile(r"^(?:please\s+)?copy\s+(?:the|this|that)\s+(?:link|url|page\s+url|address)[.!?]*$", re.I)
_SUMMARIZE_PAGE_RE = re.compile(r"^(?:please\s+)?summari[sz]e\s+(?:this|that|the)\s+(?:page|article|site|tab)[.!?]*$", re.I)
_GO_BACK_AND_OPEN_RE = re.compile(
    r"^(?:please\s+)?go\s+back(?:\s+and\s+(?:open|click|select)\s+(?:the\s+)?(?P<ord>first|1st|second|2nd|third|3rd|fourth|4th|fifth|5th|last|next|previous)(?:\s+(?:one|result|link))?)?[.!?]*$",
    re.I,
)
_SWITCH_OTHER_WIN_RE = re.compile(
    r"\b(?:the\s+)?(?:other|previous|last)\s+(?:window|app|application)\b",
    re.I,
)
_THAT_TAB_RE = re.compile(r"\b(?:that|the\s+previous|the\s+other|the\s+last)\s+tab\b", re.I)
_SAME_BUTTON_RE = re.compile(r"\b(?:the\s+)?same\s+(?:button|control|link|item)\b", re.I)
_SELECTED_ITEM_RE = re.compile(r"\b(?:the\s+)?selected\s+(?:item|file|folder)\b", re.I)
_PRONOUN_RE = re.compile(r"\b(?:this|that|it|here|there|one)\b", re.I)


def _ordinal_name(index: int) -> str:
    if index in _ORDINAL_NAMES:
        return _ORDINAL_NAMES[index]
    return f"{index}th"


@dataclass(frozen=True)
class ObservedEntity:
    """Short-lived semantic entity observed in the active UI, browser, or Explorer."""

    id: str
    kind: str  # element | result | tab | file | folder | window
    label: str
    role: str = ""
    app: str = ""
    hwnd: int = 0
    url: str = ""
    path: str = ""
    color_hint: str = ""
    rect: tuple[int, int, int, int] = (0, 0, 0, 0)
    index: int = 0  # 1-based list/visual order
    epoch: int = 0
    observed_at: float = field(default_factory=time.monotonic)
    expires_at: float = 0.0

    def is_expired(self, now: float) -> bool:
        return self.expires_at > 0 and now >= self.expires_at


@dataclass
class TaskStepState:
    step_id: str
    description: str
    action_kind: str = ""
    target_label: str = ""
    depends_on: tuple[str, ...] = ()
    status: str = "pending"  # pending | active | completed | failed | skipped | cancelled
    verification: str = ""
    recovery_note: str = ""
    attempts: int = 0
    result_summary: str = ""


@dataclass
class TaskState:
    task_id: str
    objective: str
    app: str = ""
    status: str = "active"  # idle | active | paused | completed | failed | cancelled
    steps: list[TaskStepState] = field(default_factory=list)
    current_step_index: int = 0
    pending_actions: list[str] = field(default_factory=list)
    last_error: str = ""
    corrections: list[str] = field(default_factory=list)
    created_at: float = field(default_factory=time.monotonic)
    updated_at: float = field(default_factory=time.monotonic)

    @property
    def completed_steps(self) -> list[TaskStepState]:
        return [s for s in self.steps if s.status == "completed"]

    @property
    def pending_steps(self) -> list[TaskStepState]:
        return [s for s in self.steps if s.status in {"pending", "active"}]

    @property
    def failed_steps(self) -> list[TaskStepState]:
        return [s for s in self.steps if s.status == "failed"]

    @property
    def current_step(self) -> TaskStepState | None:
        if 0 <= self.current_step_index < len(self.steps):
            return self.steps[self.current_step_index]
        return None


@dataclass(frozen=True)
class TurnClassification:
    intent: str  # new_task|continuation|correction|interruption|clarification|cancellation|resumption
    reason: str
    target_override: str = ""
    app_override: str = ""
    in_current_window: bool = False
    needs_ai: bool = False


@dataclass(frozen=True)
class ResolvedReference:
    ok: bool
    ambiguous: bool = False
    reference_text: str = ""
    kind: str = ""
    entity: ObservedEntity | None = None
    candidates: tuple[ObservedEntity, ...] = ()
    resolved_text: str = ""
    reason: str = ""
    ask_user: str = ""


class ContextManager:
    """Persistent short-term operational context, reference resolver, and task tracker."""

    def __init__(
        self,
        *,
        history: ActionHistory | None = None,
        entity_ttl_s: float = 180.0,
        instruction_ttl_s: float = 300.0,
        max_instructions: int = 20,
        max_conversation: int = 24,
        clock=time.monotonic,
    ) -> None:
        self.history = history or ActionHistory()
        self.entity_ttl_s = entity_ttl_s
        self.instruction_ttl_s = instruction_ttl_s
        self._clock = clock

        # Active & previous window / app tracking
        self.active_app: str = ""
        self.active_window_title: str = ""
        self.active_hwnd: int = 0
        self.previous_app: str = ""
        self.previous_window_title: str = ""
        self.previous_hwnd: int = 0

        # Browser state
        self.browser_name: str = ""
        self.current_tab_title: str = ""
        self.previous_tab_title: str = ""
        self.current_url: str = ""
        self.previous_url: str = ""
        self.last_search_query: str = ""
        self._search_epoch: int = 0
        self.search_results: list[ObservedEntity] = []
        self._saved_search_results: list[ObservedEntity] = []  # preserved for "go back and open third one"
        self.last_result_index: int = 0
        self.tabs: list[ObservedEntity] = []
        self.last_tab_index: int = 0

        # File Explorer state
        self.explorer_dir: str = ""
        self.listed_files: list[ObservedEntity] = []
        self.selected_files: list[ObservedEntity] = []
        self.last_file_index: int = 0
        self.last_file_operation: dict[str, str] = {}

        # UI element tracking
        self.ui_elements: list[ObservedEntity] = []
        self.last_element: ObservedEntity | None = None

        # Short-term operational logs (bounded, no screenshots/secrets)
        self.recent_instructions: deque[tuple[float, str]] = deque(maxlen=max_instructions)
        self.recent_actions: deque[dict[str, Any]] = deque(maxlen=max_instructions)
        self.recent_results: deque[str] = deque(maxlen=max_instructions)
        self.conversation: deque[tuple[str, str]] = deque(maxlen=max_conversation)

        # Task state
        self.current_task: TaskState | None = None
        self.suspended_tasks: list[TaskState] = []

    # ── Context updates & automatic invalidation ──────────────────────────────

    def _expires(self) -> float:
        return self._clock() + self.entity_ttl_s

    def _prune_expired(self) -> None:
        now = self._clock()
        self.search_results = [e for e in self.search_results if not e.is_expired(now)]
        self._saved_search_results = [e for e in self._saved_search_results if not e.is_expired(now)]
        self.tabs = [e for e in self.tabs if not e.is_expired(now)]
        self.listed_files = [e for e in self.listed_files if not e.is_expired(now)]
        self.selected_files = [e for e in self.selected_files if not e.is_expired(now)]
        self.ui_elements = [e for e in self.ui_elements if not e.is_expired(now)]
        if self.last_element is not None and self.last_element.is_expired(now):
            self.last_element = None
        while self.recent_instructions and (now - self.recent_instructions[0][0]) > self.instruction_ttl_s:
            self.recent_instructions.popleft()

    def update_scene(self, snap: SceneSnapshot | None) -> None:
        """Update active app/window/folder from perception and invalidate stale entities."""
        self._prune_expired()
        if snap is None:
            return
        if snap.hwnd and snap.hwnd != self.active_hwnd:
            if self.active_hwnd:
                self.previous_hwnd = self.active_hwnd
                self.previous_app = self.active_app
                self.previous_window_title = self.active_window_title
            old_hwnd = self.active_hwnd
            self.active_hwnd = snap.hwnd
            self.active_app = snap.app_name or self.active_app
            self.active_window_title = snap.window_title or self.active_window_title
            # UI elements from the previous window are no longer safely valid.
            self.ui_elements = [e for e in self.ui_elements if e.hwnd == snap.hwnd]
            if self.last_element is not None and self.last_element.hwnd != snap.hwnd:
                self.last_element = None
            if old_hwnd and self.current_task and self.current_task.status == "active":
                if self.active_app:
                    self.current_task.app = self.active_app
        else:
            if snap.app_name:
                self.active_app = snap.app_name
            if snap.window_title:
                self.active_window_title = snap.window_title

        low_app = self.active_app.lower()
        for b in ("chrome", "edge", "msedge", "firefox", "brave"):
            if b in low_app:
                self.browser_name = "edge" if b == "msedge" else b
                if snap.window_title and snap.window_title != self.current_tab_title:
                    if self.current_tab_title:
                        self.previous_tab_title = self.current_tab_title
                    self.current_tab_title = snap.window_title
                break

        if snap.current_path and snap.current_path != self.explorer_dir:
            self.record_directory(snap.current_path)

    def invalidate_window(self, hwnd: int) -> None:
        """Drop all cached UI references bound to a closed window."""
        self.ui_elements = [e for e in self.ui_elements if e.hwnd != hwnd]
        self.tabs = [e for e in self.tabs if e.hwnd != hwnd]
        if self.last_element is not None and self.last_element.hwnd == hwnd:
            self.last_element = None
        if self.active_hwnd == hwnd:
            self.active_hwnd = 0
            self.active_window_title = ""

    def record_search(self, query: str, results: list[dict[str, Any]] | None = None, *, browser: str = "") -> None:
        """Record a new search, invalidating previous search result references."""
        self._search_epoch += 1
        self.last_search_query = (query or "").strip()
        if browser:
            self.browser_name = browser.lower()
        self.last_result_index = 0
        self.search_results = []
        self._saved_search_results = []
        self.ui_elements = []
        self.last_element = None
        now = self._clock()
        exp = now + self.entity_ttl_s
        for idx, item in enumerate(results or [], 1):
            ent = ObservedEntity(
                id=f"res_{self._search_epoch}_{idx}",
                kind="result",
                label=str(item.get("title") or item.get("label") or "").strip(),
                role="AXLink",
                app=self.browser_name or self.active_app,
                hwnd=int(item.get("hwnd") or self.active_hwnd or 0),
                url=str(item.get("url") or ""),
                rect=tuple(item.get("rect") or (0, 0, 0, 0)),
                index=idx,
                epoch=self._search_epoch,
                observed_at=now,
                expires_at=exp,
            )
            self.search_results.append(ent)
        self._saved_search_results = list(self.search_results)
        self.history.record("search", target=self.browser_name or "browser", query=self.last_search_query, hwnd=self.active_hwnd)

    def record_navigation(self, *, url: str = "", tab_title: str = "", from_search_result: int = 0) -> None:
        """Update current/previous page URL and tab title, invalidating old page elements."""
        if url and url != self.current_url:
            if self.current_url:
                self.previous_url = self.current_url
            self.current_url = url
        if tab_title and tab_title != self.current_tab_title:
            if self.current_tab_title:
                self.previous_tab_title = self.current_tab_title
            self.current_tab_title = tab_title
        if from_search_result > 0:
            self.last_result_index = from_search_result
        self.ui_elements = []
        self.last_element = None

    def restore_previous_results(self) -> list[ObservedEntity]:
        """Restore saved search results when user goes back to the SERP."""
        self._prune_expired()
        if self._saved_search_results:
            self.search_results = list(self._saved_search_results)
        if self.previous_url:
            self.current_url, self.previous_url = self.previous_url, self.current_url
        if self.previous_tab_title:
            self.current_tab_title, self.previous_tab_title = self.previous_tab_title, self.current_tab_title
        return list(self.search_results)

    def record_tabs(self, tabs: list[dict[str, Any]], *, active_index: int = 0) -> None:
        now = self._clock()
        exp = now + self.entity_ttl_s
        self.tabs = [
            ObservedEntity(
                id=f"tab_{idx}",
                kind="tab",
                label=str(t.get("title") or "").strip(),
                role="AXTab",
                app=self.browser_name or self.active_app,
                hwnd=int(t.get("hwnd") or self.active_hwnd or 0),
                url=str(t.get("url") or ""),
                index=idx,
                observed_at=now,
                expires_at=exp,
            )
            for idx, t in enumerate(tabs, 1)
        ]
        if active_index > 0:
            self.last_tab_index = active_index

    def record_directory(
        self,
        path: str,
        files: list[str] | None = None,
        *,
        selected: list[str] | None = None,
    ) -> None:
        """Update active File Explorer folder; changing directories invalidates old selections."""
        norm_new = str(path or "").strip()
        if norm_new != self.explorer_dir:
            self.selected_files = []
            self.listed_files = []
            self.last_file_index = 0
            self.explorer_dir = norm_new
        now = self._clock()
        exp = now + self.entity_ttl_s
        if files is not None:
            self.listed_files = [
                ObservedEntity(
                    id=f"file_{idx}",
                    kind="file",
                    label=name,
                    path=str(Path(self.explorer_dir) / name) if self.explorer_dir else name,
                    app="explorer.exe",
                    hwnd=self.active_hwnd,
                    index=idx,
                    observed_at=now,
                    expires_at=exp,
                )
                for idx, name in enumerate(files, 1)
            ]
        if selected is not None:
            self.selected_files = [
                ObservedEntity(
                    id=f"sel_{idx}",
                    kind="file",
                    label=name,
                    path=str(Path(self.explorer_dir) / name) if self.explorer_dir else name,
                    app="explorer.exe",
                    hwnd=self.active_hwnd,
                    index=idx,
                    observed_at=now,
                    expires_at=exp,
                )
                for idx, name in enumerate(selected, 1)
            ]
            if self.selected_files and self.listed_files:
                sel_name = self.selected_files[0].label.lower()
                for f in self.listed_files:
                    if f.label.lower() == sel_name:
                        self.last_file_index = f.index
                        break

    def record_ui_elements(self, elements: list[dict[str, Any]], *, hwnd: int = 0) -> None:
        now = self._clock()
        exp = now + self.entity_ttl_s
        use_hwnd = hwnd or self.active_hwnd
        self.ui_elements = [
            ObservedEntity(
                id=f"el_{idx}",
                kind="element",
                label=str(el.get("title") or el.get("label") or "").strip(),
                role=str(el.get("role") or ""),
                app=self.active_app,
                hwnd=use_hwnd,
                color_hint=str(el.get("color") or "").lower(),
                rect=(
                    int(el.get("x", 0)),
                    int(el.get("y", 0)),
                    int(el.get("w", 0)),
                    int(el.get("h", 0)),
                ),
                index=idx,
                observed_at=now,
                expires_at=exp,
            )
            for idx, el in enumerate(elements, 1)
            if str(el.get("title") or el.get("label") or "").strip()
        ]

    def record_turn(self, user_text: str, reply: str = "", *, action_kind: str = "", target: str = "") -> None:
        """Record sanitized instruction, result, and conversation turn."""
        safe_user = "[redacted credential input]" if _CREDENTIAL_RE.search(user_text or "") else (user_text or "").strip()
        self.recent_instructions.append((self._clock(), safe_user))
        if reply:
            self.recent_results.append(reply.strip()[:240])
            self.conversation.append((safe_user, reply.strip()[:240]))
        if action_kind:
            self.recent_actions.append(
                {
                    "kind": action_kind,
                    "target": target,
                    "app": self.active_app,
                    "hwnd": self.active_hwnd,
                    "at": self._clock(),
                }
            )

    def record_file_operation(self, op: str, *, pattern: str = "", file_name: str = "") -> None:
        self.last_file_operation = {"op": op, "pattern": pattern, "file": file_name}
        if file_name and self.listed_files:
            for f in self.listed_files:
                if f.label.lower() == file_name.lower():
                    self.last_file_index = f.index
                    break

    # ── Task state management ─────────────────────────────────────────────────

    def start_task(self, objective: str, steps: list[TaskStepState] | None = None, *, app: str = "") -> TaskState:
        if self.current_task is not None and self.current_task.status == "active":
            self.current_task.status = "paused"
            self.suspended_tasks.append(self.current_task)
        tid = f"task_{uuid.uuid4().hex[:8]}"
        task = TaskState(
            task_id=tid,
            objective=objective.strip(),
            app=app or self.active_app,
            status="active",
            steps=list(steps or []),
            pending_actions=[s.description for s in (steps or [])],
        )
        self.current_task = task
        return task

    def next_ready_step(self) -> TaskStepState | None:
        task = self.current_task
        if task is None or task.status != "active":
            return None
        done_ids = {s.step_id for s in task.steps if s.status == "completed"}
        for idx, step in enumerate(task.steps):
            if step.status == "pending" and all(dep in done_ids for dep in step.depends_on):
                task.current_step_index = idx
                step.status = "active"
                step.attempts += 1
                task.updated_at = self._clock()
                return step
        return None

    def complete_current_step(self, *, verification: str = "", result_summary: str = "") -> None:
        task = self.current_task
        if task is None:
            return
        step = task.current_step
        if step is not None:
            step.status = "completed"
            step.verification = verification
            step.result_summary = result_summary
            if step.description in task.pending_actions:
                task.pending_actions.remove(step.description)
        task.updated_at = self._clock()
        if task.steps and all(s.status in {"completed", "skipped"} for s in task.steps):
            task.status = "completed"

    def fail_current_step(self, error: str, *, recovery_note: str = "") -> None:
        task = self.current_task
        if task is None:
            return
        step = task.current_step
        if step is not None:
            step.status = "failed"
            step.verification = error
            step.recovery_note = recovery_note
        task.last_error = error
        task.status = "failed"
        task.updated_at = self._clock()

    def pause_task(self) -> TaskState | None:
        if self.current_task is not None and self.current_task.status == "active":
            self.current_task.status = "paused"
            self.current_task.updated_at = self._clock()
        return self.current_task

    def resume_task(self) -> TaskState | None:
        if self.current_task is not None and self.current_task.status == "paused":
            self.current_task.status = "active"
            self.current_task.updated_at = self._clock()
            return self.current_task
        if self.suspended_tasks:
            restored = self.suspended_tasks.pop()
            restored.status = "active"
            restored.updated_at = self._clock()
            self.current_task = restored
            return restored
        return None

    def cancel_task(self) -> TaskState | None:
        task = self.current_task
        if task is None:
            return None
        task.status = "cancelled"
        for s in task.steps:
            if s.status in {"pending", "active"}:
                s.status = "cancelled"
        task.pending_actions.clear()
        task.updated_at = self._clock()
        return task

    def apply_correction(self, text: str, *, target_override: str = "", app_override: str = "") -> None:
        if self.current_task is not None:
            self.current_task.corrections.append(text.strip())
            if app_override:
                self.current_task.app = app_override
            step = self.current_task.current_step
            if step is not None and target_override:
                step.target_label = target_override
            self.current_task.updated_at = self._clock()

    # ── Turn classification ───────────────────────────────────────────────────

    def classify_turn(self, text: str) -> TurnClassification:
        raw = (text or "").strip()
        if not raw:
            return TurnClassification("clarification", "empty instruction")
        if _CANCEL_RE.match(raw):
            return TurnClassification("cancellation", "explicit stop/cancel")
        if _INTERRUPT_RE.match(raw):
            return TurnClassification("interruption", "explicit pause/wait")
        if _RESUME_RE.match(raw):
            return TurnClassification("resumption", "explicit resume/continue")
        if _CLARIFY_RE.match(raw):
            return TurnClassification("clarification", "user asked for clarification")
        m_cor = _CORRECTION_RE.match(raw)
        if m_cor or _INSTEAD_APP_RE.search(raw):
            m_app = _INSTEAD_APP_RE.search(raw)
            m_ord = _ORD_REF_RE.search(raw)
            return TurnClassification(
                "correction",
                "user corrected target, app, or window",
                target_override=m_ord.group(0) if m_ord else "",
                app_override=(m_app.group(1).lower() if m_app else ""),
                in_current_window=("current window" in raw.lower()),
            )
        has_context = bool(
            self.search_results
            or self._saved_search_results
            or self.selected_files
            or self.listed_files
            or self.tabs
            or self.ui_elements
            or self.previous_hwnd
            or self.current_url
            or (self.current_task and self.current_task.status in {"active", "paused"})
        )
        if has_context and (
            _ORD_REF_RE.search(raw)
            or _REPEAT_NEXT_RE.search(raw)
            or _MOVE_PRONOUN_RE.match(raw)
            or _COPY_LINK_RE.match(raw)
            or _SUMMARIZE_PAGE_RE.match(raw)
            or _GO_BACK_AND_OPEN_RE.match(raw)
            or _SWITCH_OTHER_WIN_RE.search(raw)
            or _THAT_TAB_RE.search(raw)
            or _SAME_BUTTON_RE.search(raw)
            or _SELECTED_ITEM_RE.search(raw)
            or _COLOR_BUTTON_RE.search(raw)
            or _PRONOUN_RE.search(raw)
        ):
            return TurnClassification("continuation", "follows active task or screen reference")
        return TurnClassification("new_task", "standalone new instruction", needs_ai=False)

    # ── Deterministic reference resolution ────────────────────────────────────

    def _pick_from_list(
        self,
        items: list[ObservedEntity],
        ord_word: str,
        last_index: int,
        ref_text: str,
        kind: str,
    ) -> ResolvedReference:
        if not items:
            return ResolvedReference(ok=False, reference_text=ref_text, kind=kind, reason=f"No active {kind}s in context.")
        low = ord_word.lower()
        if low == "next":
            idx = last_index + 1 if last_index > 0 else 1
        elif low == "previous":
            idx = last_index - 1 if last_index > 1 else 1
        else:
            val = _ORDINAL_WORDS.get(low, 1)
            idx = len(items) if val == -1 else val
        if 1 <= idx <= len(items):
            ent = items[idx - 1]
            return ResolvedReference(
                ok=True,
                reference_text=ref_text,
                kind=kind,
                entity=ent,
                resolved_text=ent.label,
                reason=f"resolved to {kind} #{idx}: {ent.label!r}",
            )
        return ResolvedReference(
            ok=False,
            reference_text=ref_text,
            kind=kind,
            reason=f"Requested {kind} #{idx}, but only {len(items)} available.",
        )

    def resolve_reference(self, text: str) -> ResolvedReference:
        """Resolve pronouns, ordinals, and relative references against live short-term context."""
        self._prune_expired()
        raw = (text or "").strip()

        # 1. "the other window" / "previous window"
        if _SWITCH_OTHER_WIN_RE.search(raw):
            if self.previous_hwnd or self.previous_app:
                ent = ObservedEntity(
                    id=f"win_{self.previous_hwnd}",
                    kind="window",
                    label=self.previous_app or self.previous_window_title,
                    hwnd=self.previous_hwnd,
                )
                return ResolvedReference(
                    ok=True,
                    reference_text=raw,
                    kind="window",
                    entity=ent,
                    resolved_text=ent.label,
                    reason=f"previous window: {ent.label!r}",
                )
            return ResolvedReference(ok=False, reference_text=raw, kind="window", reason="No previous window recorded.")

        # 2. "that tab" / "the previous tab"
        if _THAT_TAB_RE.search(raw):
            if self.previous_tab_title:
                ent = ObservedEntity(id="tab_prev", kind="tab", label=self.previous_tab_title, app=self.browser_name)
                return ResolvedReference(
                    ok=True,
                    reference_text=raw,
                    kind="tab",
                    entity=ent,
                    resolved_text=ent.label,
                    reason=f"previous tab: {ent.label!r}",
                )
            return self._pick_from_list(self.tabs, "previous", self.last_tab_index, raw, "tab")

        # 3. "the same button"
        if _SAME_BUTTON_RE.search(raw):
            if self.last_element is not None:
                return ResolvedReference(
                    ok=True,
                    reference_text=raw,
                    kind="element",
                    entity=self.last_element,
                    resolved_text=self.last_element.label,
                    reason=f"last element: {self.last_element.label!r}",
                )
            return ResolvedReference(ok=False, reference_text=raw, kind="element", reason="No previous button/element remembered.")

        # 4. "the blue button" (color hint)
        m_col = _COLOR_BUTTON_RE.search(raw)
        if m_col:
            color = m_col.group(1).lower()
            hits = [e for e in self.ui_elements if e.role in {"AXButton", "button", ""} and color in (e.color_hint + " " + e.label.lower())]
            if len(hits) == 1:
                return ResolvedReference(ok=True, reference_text=m_col.group(0), kind="element", entity=hits[0], resolved_text=hits[0].label)
            if len(hits) > 1:
                names = ", ".join(h.label for h in hits[:3])
                return ResolvedReference(
                    ok=False,
                    ambiguous=True,
                    reference_text=m_col.group(0),
                    kind="element",
                    candidates=tuple(hits),
                    reason=f"multiple {color} buttons visible",
                    ask_user=f"I see multiple {color} buttons ({names}). Which one should I click?",
                )
            return ResolvedReference(ok=False, reference_text=m_col.group(0), kind="element", reason=f"No {color} button found in current window.")

        # 5. "the selected item/file"
        if _SELECTED_ITEM_RE.search(raw):
            if len(self.selected_files) == 1:
                ent = self.selected_files[0]
                return ResolvedReference(ok=True, reference_text=raw, kind="file", entity=ent, resolved_text=ent.label)
            if len(self.selected_files) > 1:
                names = ", ".join(f.label for f in self.selected_files[:3])
                return ResolvedReference(
                    ok=False,
                    ambiguous=True,
                    reference_text=raw,
                    kind="file",
                    candidates=tuple(self.selected_files),
                    reason="multiple files selected",
                    ask_user=f"Multiple items are selected ({names}). Which one do you mean?",
                )
            return ResolvedReference(ok=False, reference_text=raw, kind="file", reason="No file is currently selected.")

        # 6. Ordinal references: "first/second/third/next/previous one/result/link/file/tab"
        m_ord = _ORD_REF_RE.search(raw)
        if m_ord:
            ord_word = m_ord.group("ord").lower()
            noun = m_ord.group("noun").lower()
            if noun in {"result", "link"}:
                pool = self.search_results or self._saved_search_results
                return self._pick_from_list(pool, ord_word, self.last_result_index, m_ord.group(0), "result")
            if noun in {"file", "folder", "item"}:
                return self._pick_from_list(self.listed_files, ord_word, self.last_file_index, m_ord.group(0), "file")
            if noun == "tab":
                return self._pick_from_list(self.tabs, ord_word, self.last_tab_index, m_ord.group(0), "tab")
            if noun == "button":
                btns = [e for e in self.ui_elements if e.role in {"AXButton", "button"}]
                return self._pick_from_list(btns, ord_word, 0, m_ord.group(0), "element")
            # Generic "one": prefer active search results, then listed files, then tabs
            if self.search_results or self._saved_search_results:
                return self._pick_from_list(self.search_results or self._saved_search_results, ord_word, self.last_result_index, m_ord.group(0), "result")
            if self.listed_files:
                return self._pick_from_list(self.listed_files, ord_word, self.last_file_index, m_ord.group(0), "file")
            if self.tabs:
                return self._pick_from_list(self.tabs, ord_word, self.last_tab_index, m_ord.group(0), "tab")
            return ResolvedReference(
                ok=False,
                ambiguous=True,
                reference_text=m_ord.group(0),
                reason="no active list to index",
                ask_user=f"What does {m_ord.group(0)!r} refer to (a search result, tab, or file)?",
            )

        # 7. Pronoun "it/that/this"
        if _PRONOUN_RE.search(raw):
            if len(self.selected_files) == 1:
                return ResolvedReference(ok=True, reference_text=raw, kind="file", entity=self.selected_files[0], resolved_text=self.selected_files[0].label)
            if len(self.selected_files) > 1:
                names = ", ".join(f.label for f in self.selected_files[:3])
                return ResolvedReference(
                    ok=False,
                    ambiguous=True,
                    reference_text=raw,
                    kind="file",
                    candidates=tuple(self.selected_files),
                    reason="multiple files selected",
                    ask_user=f"Multiple files are selected ({names}). Which one should I use?",
                )
            if self.current_url and ("page" in raw.lower() or "link" in raw.lower() or "url" in raw.lower()):
                ent = ObservedEntity(id="cur_page", kind="result", label=self.current_tab_title or self.current_url, url=self.current_url)
                return ResolvedReference(ok=True, reference_text=raw, kind="page", entity=ent, resolved_text=self.current_url)
            if self.last_element is not None:
                return ResolvedReference(ok=True, reference_text=raw, kind="element", entity=self.last_element, resolved_text=self.last_element.label)
            last_ev = self.history.last_window_target()
            if last_ev is not None and last_ev.target:
                ent = ObservedEntity(id="hist_last", kind=last_ev.kind, label=last_ev.target, hwnd=last_ev.hwnd, url=last_ev.url)
                return ResolvedReference(ok=True, reference_text=raw, kind=last_ev.kind, entity=ent, resolved_text=last_ev.target)
            return ResolvedReference(
                ok=False,
                ambiguous=True,
                reference_text=raw,
                reason="no unambiguous referent in context",
                ask_user="I'm not sure what you're referring to. Could you name it?",
            )

        return ResolvedReference(ok=False, reference_text=raw, reason="no reference found")

    # ── Deterministic conversational rewrite ──────────────────────────────────

    def rewrite_with_context(self, text: str) -> tuple[str, ResolvedReference | None]:
        """Rewrite natural follow-up phrases into explicit commands without calling an LLM."""
        raw = (text or "").strip()
        if not raw:
            return raw, None

        if _COPY_LINK_RE.match(raw):
            return "copy the current URL", ResolvedReference(
                ok=True, reference_text=raw, kind="page", resolved_text=self.current_url or "current URL"
            )

        if _SUMMARIZE_PAGE_RE.match(raw) and (self.current_url or self.current_tab_title):
            target = self.current_tab_title or self.current_url
            return f"summarise {target}", ResolvedReference(
                ok=True, reference_text=raw, kind="page", resolved_text=target
            )

        m_back = _GO_BACK_AND_OPEN_RE.match(raw)
        if m_back:
            ord_word = (m_back.group("ord") or "").lower()
            self.restore_previous_results()
            if ord_word:
                ref = self._pick_from_list(self.search_results, ord_word, self.last_result_index, ord_word, "result")
                if ref.ok and ref.entity is not None:
                    self.last_result_index = ref.entity.index
                    return f"go back and open the {_ordinal_name(ref.entity.index)} result", ref
                return raw, ref
            return "go back", ResolvedReference(ok=True, reference_text=raw, kind="page", resolved_text="previous page")

        m_rep = _REPEAT_NEXT_RE.search(raw)
        if m_rep and self.last_file_operation and self.listed_files:
            which = (m_rep.group("which") or "next").lower()
            ref = self._pick_from_list(self.listed_files, which, self.last_file_index, m_rep.group(0), "file")
            if ref.ok and ref.entity is not None:
                op = self.last_file_operation.get("op", "")
                pat = self.last_file_operation.get("pattern", "")
                self.last_file_index = ref.entity.index
                if op == "rename" and pat:
                    stem = Path(ref.entity.label).stem
                    suffix = Path(ref.entity.label).suffix
                    new_name = f"{pat}_{ref.entity.index}{suffix}" if "{n}" not in pat else pat.replace("{n}", str(ref.entity.index))
                    return f"rename {ref.entity.label} to {new_name}" + (f" in {Path(self.explorer_dir).name}" if self.explorer_dir else ""), ref
                return f"{op} {ref.entity.label}".strip(), ref
            return raw, ref

        m_mv = _MOVE_PRONOUN_RE.match(raw)
        if m_mv:
            ref = self.resolve_reference(raw)
            if not ref.ok or ref.entity is None:
                return raw, ref
            dest = m_mv.group("dest").strip()
            src_folder = f" from {Path(self.explorer_dir).name}" if self.explorer_dir else ""
            return f"move {ref.entity.label}{src_folder} to {dest}", ref

        # "Actually, open the second one" / "open the third one" / "open the next one"
        m_ord = _ORD_REF_RE.search(raw)
        if m_ord:
            ref = self.resolve_reference(raw)
            if ref.ok and ref.entity is not None:
                if ref.kind == "result":
                    self.last_result_index = ref.entity.index
                    return f"open the {_ordinal_name(ref.entity.index)} result", ref
                if ref.kind == "tab":
                    self.last_tab_index = ref.entity.index
                    return f"switch to tab {ref.entity.label}", ref
                if ref.kind == "file" and "select" in raw.lower():
                    self.last_file_index = ref.entity.index
                    return f"select {ref.entity.label}", ref
            elif ref.ambiguous:
                return raw, ref

        # "use Firefox instead"
        m_app = _INSTEAD_APP_RE.search(raw)
        if m_app:
            new_app = m_app.group(1).lower()
            if self.last_search_query:
                self.browser_name = new_app
                return f"search {new_app} for {self.last_search_query}", ResolvedReference(
                    ok=True, reference_text=raw, kind="app", resolved_text=new_app
                )
            return f"open {new_app}", ResolvedReference(ok=True, reference_text=raw, kind="app", resolved_text=new_app)

        # "the other window"
        if _SWITCH_OTHER_WIN_RE.search(raw):
            ref = self.resolve_reference(raw)
            if ref.ok and ref.entity is not None:
                return f"switch to {ref.entity.label}", ref
            return raw, ref

        # "that tab" / "the previous tab"
        if _THAT_TAB_RE.search(raw):
            ref = self.resolve_reference(raw)
            if ref.ok and ref.entity is not None:
                return f"switch to tab {ref.entity.label}", ref
            return raw, ref

        return raw, None

    def snapshot_dict(self) -> dict[str, Any]:
        """Compact privacy-safe summary of current operational context."""
        self._prune_expired()
        return {
            "active_app": self.active_app,
            "active_window": self.active_window_title,
            "active_hwnd": self.active_hwnd,
            "previous_app": self.previous_app,
            "browser": self.browser_name,
            "current_tab": self.current_tab_title,
            "current_url": self.current_url,
            "previous_url": self.previous_url,
            "last_search_query": self.last_search_query,
            "search_result_count": len(self.search_results),
            "explorer_dir": self.explorer_dir,
            "selected_files": [f.label for f in self.selected_files],
            "task_id": self.current_task.task_id if self.current_task else "",
            "task_status": self.current_task.status if self.current_task else "idle",
        }
