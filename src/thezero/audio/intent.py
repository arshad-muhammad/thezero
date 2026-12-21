"""Intent classification, wake-word parsing, and multi-turn conversation memory."""

from __future__ import annotations

import json
import re
import time
from collections import deque
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .. import instant
from .utterance import is_hallucination_or_filler, is_stop

_WAKE_PATTERNS = (
    re.compile(r"^(?:hey\s+|ok(?:ay)?\s+)?(?:the\s*zero|thezero)\b[,:\s-]*(.*)$", re.I),
    re.compile(r"^(?:hey\s+)?zero\b[,:\s-]+(.*)$", re.I),
)
_SLEEP_PHRASES = re.compile(
    r"^(?:go\s+to\s+sleep|stop\s+listening|sleep\s+now|bye\s+thezero|thank\s+you\s+thezero|stand\s+by)$",
    re.I,
)
_PAUSE_PHRASES = re.compile(r"^(?:pause|pause\s+listening|hold\s+on|wait\s+a\s+sec(?:ond)?)$", re.I)
_RESUME_PHRASES = re.compile(r"^(?:resume|resume\s+listening|wake\s+up|listen)$", re.I)
_QUESTION_START = re.compile(
    r"^(?:what|who|where|when|why|how|which|can\s+you\s+explain|summarize|explain|tell\s+me|describe|read\s+this)\b",
    re.I,
)
_CONTEXT_REF = re.compile(
    r"\b(?:it|that|this|those|these|there|same\s+thing|first\s+result|previous|again|that\s+tab|this\s+page)\b",
    re.I,
)
_FOLLOWUP_LEAD = re.compile(
    r"^(?:now|next|then|also|instead)\s+(.+)$",
    re.I,
)
_TOO_AMBIGUOUS = re.compile(r"^(?:open|click|type|press|go|close|do\s+it|do\s+that)$", re.I)


def strip_wake_word(text: str) -> tuple[str, bool]:
    """Return (remaining_text, woke) if `text` starts with a TheZero wake phrase."""
    cleaned = " ".join((text or "").strip().split())
    if not cleaned:
        return "", False
    for rx in _WAKE_PATTERNS:
        m = rx.match(cleaned)
        if m:
            return m.group(1).strip(), True
    return cleaned, False


@dataclass
class ConversationTurn:
    role: str  # "user" | "assistant"
    text: str
    t: float
    action: str = ""


@dataclass
class TaskContext:
    """Persistent structured desktop task & execution state across turns and follow-ups."""

    task_id: str = ""
    original_instruction: str = ""
    current_app: str = ""
    current_window: str = ""
    current_hwnd: int = 0
    current_location: str = ""
    screen_state: str = ""
    completed_steps: list[str] = field(default_factory=list)
    pending_steps: list[str] = field(default_factory=list)
    current_action: str = ""
    last_verified_result: str = ""
    errors: list[str] = field(default_factory=list)
    recoveries: int = 0
    status: str = "idle"
    updated_t: float = field(default_factory=time.time)

    def begin_task(self, task_id: str, instruction: str, pending: list[str] | None = None) -> None:
        self.task_id = task_id
        self.original_instruction = instruction.strip()
        self.completed_steps = []
        self.pending_steps = list(pending or [])
        self.current_action = ""
        self.last_verified_result = ""
        self.errors = []
        self.recoveries = 0
        self.status = "running"
        self.updated_t = time.time()

    def steer(self, instruction: str) -> None:
        """Apply user redirection without discarding verified completed work."""
        clean = instruction.strip()
        if clean:
            self.pending_steps.append(clean)
        self.status = "running"
        self.updated_t = time.time()

    def record_step(self, step: str, *, result: str = "", location: str = "") -> None:
        clean = step.strip()
        if clean and (not self.completed_steps or self.completed_steps[-1] != clean):
            self.completed_steps.append(clean)
            if len(self.completed_steps) > 16:
                self.completed_steps = self.completed_steps[-16:]
        if clean in self.pending_steps:
            self.pending_steps.remove(clean)
        self.current_action = clean
        if result:
            self.last_verified_result = result
        if location:
            self.current_location = location
        self.updated_t = time.time()

    def record_error(self, error: str, *, recovered: bool = False) -> None:
        if error:
            self.errors = (self.errors + [error[:160]])[-8:]
        if recovered:
            self.recoveries += 1
        self.updated_t = time.time()

    def update_scene(self, scene: Any | None) -> None:
        if scene is None:
            return
        app = str(getattr(scene, "app_name", "") or "")
        win = str(getattr(scene, "window_title", "") or "")
        hwnd = int(getattr(scene, "hwnd", 0) or 0)
        path = str(getattr(scene, "current_path", "") or "")
        dialog = str(getattr(scene, "dialog_title", "") or "")
        if app:
            self.current_app = app
        if win:
            self.current_window = win
        if hwnd:
            self.current_hwnd = hwnd
        if path:
            self.current_location = path
        if "who's using chrome" in win.lower():
            self.screen_state = "chrome_profile_picker"
        elif dialog:
            self.screen_state = f"dialog:{dialog[:40]}"
        elif app.lower() == "explorer.exe" or "file explorer" in win.lower():
            self.screen_state = "file_explorer"
        elif app.lower() == "chrome.exe" or "chrome" in win.lower():
            self.screen_state = "chrome_browser"
        elif app:
            self.screen_state = "app_active"
        self.updated_t = time.time()

    def summary(self) -> str:
        lines: list[str] = []
        if self.original_instruction:
            lines.append(f"Goal: {self.original_instruction[:140]}")
        loc_parts = [p for p in (self.current_app, self.current_window[:60], self.current_location) if p]
        if loc_parts:
            lines.append("Desktop state: " + " | ".join(loc_parts))
        if self.screen_state:
            lines.append(f"Screen mode: {self.screen_state}")
        if self.completed_steps:
            lines.append("Completed: " + "; ".join(self.completed_steps[-5:]))
        if self.pending_steps:
            lines.append("Pending: " + "; ".join(self.pending_steps[:4]))
        if self.last_verified_result:
            lines.append(f"Last verified: {self.last_verified_result[:120]}")
        if self.errors:
            lines.append(f"Recent errors ({len(self.errors)}): {self.errors[-1]}")
        return "\n".join(lines)

    def to_dict(self) -> dict[str, Any]:
        return {
            "task_id": self.task_id,
            "original_instruction": self.original_instruction,
            "current_app": self.current_app,
            "current_window": self.current_window,
            "current_hwnd": self.current_hwnd,
            "current_location": self.current_location,
            "screen_state": self.screen_state,
            "completed_steps": list(self.completed_steps),
            "pending_steps": list(self.pending_steps),
            "current_action": self.current_action,
            "last_verified_result": self.last_verified_result,
            "errors": list(self.errors),
            "recoveries": self.recoveries,
            "status": self.status,
            "updated_t": self.updated_t,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "TaskContext":
        return cls(
            task_id=str(data.get("task_id") or ""),
            original_instruction=str(data.get("original_instruction") or ""),
            current_app=str(data.get("current_app") or ""),
            current_window=str(data.get("current_window") or ""),
            current_hwnd=int(data.get("current_hwnd") or 0),
            current_location=str(data.get("current_location") or ""),
            screen_state=str(data.get("screen_state") or ""),
            completed_steps=list(data.get("completed_steps") or []),
            pending_steps=list(data.get("pending_steps") or []),
            current_action=str(data.get("current_action") or ""),
            last_verified_result=str(data.get("last_verified_result") or ""),
            errors=list(data.get("errors") or []),
            recoveries=int(data.get("recoveries") or 0),
            status=str(data.get("status") or "idle"),
            updated_t=float(data.get("updated_t") or time.time()),
        )


@dataclass
class ConversationMemory:
    """Rolling desktop conversation context and persistent TaskContext for natural follow-up commands."""

    max_turns: int = 12
    ttl_s: float = 1800.0
    turns: deque[ConversationTurn] = field(default_factory=lambda: deque(maxlen=12))
    last_app: str = ""
    last_target: str = ""
    last_command: str = ""
    last_scroll: tuple[float, int, int] | None = None
    task_context: TaskContext = field(default_factory=TaskContext)
    persist_path: Path | None = None

    def __post_init__(self) -> None:
        if self.persist_path is not None and self.persist_path.is_file():
            self.load()

    def save(self) -> None:
        if self.persist_path is None:
            return
        try:
            self.persist_path.parent.mkdir(parents=True, exist_ok=True)
            payload = {
                "last_app": self.last_app,
                "last_target": self.last_target,
                "last_command": self.last_command,
                "task_context": self.task_context.to_dict(),
                "turns": [
                    {"role": t.role, "text": t.text, "t": t.t, "action": t.action}
                    for t in list(self.turns)[-self.max_turns :]
                ],
            }
            self.persist_path.write_text(json.dumps(payload, indent=2), encoding="utf-8")
        except Exception:
            pass

    def load(self) -> None:
        if self.persist_path is None or not self.persist_path.is_file():
            return
        try:
            data = json.loads(self.persist_path.read_text(encoding="utf-8"))
            self.last_app = str(data.get("last_app") or self.last_app)
            self.last_target = str(data.get("last_target") or self.last_target)
            self.last_command = str(data.get("last_command") or self.last_command)
            if isinstance(data.get("task_context"), dict):
                self.task_context = TaskContext.from_dict(data["task_context"])
            for row in data.get("turns") or []:
                self.turns.append(
                    ConversationTurn(
                        str(row.get("role", "user")),
                        str(row.get("text", "")),
                        float(row.get("t", time.monotonic())),
                        str(row.get("action", "")),
                    )
                )
        except Exception:
            pass

    def add_user(self, text: str, *, now: float | None = None) -> None:
        self.turns.append(ConversationTurn("user", text, time.monotonic() if now is None else now))
        self.save()

    def add_assistant(self, text: str, *, action: str = "", now: float | None = None) -> None:
        self.turns.append(ConversationTurn("assistant", text, time.monotonic() if now is None else now, action=action))
        self.save()

    def recent(self, *, now: float | None = None) -> list[ConversationTurn]:
        t = time.monotonic() if now is None else now
        return [row for row in self.turns if (t - row.t) <= self.ttl_s]

    def context_prompt(self, user_text: str) -> str:
        """Enrich follow-up utterances with recent conversation & structured TaskContext."""
        recent = self.recent()[-6:]
        task_sum = self.task_context.summary()
        if not recent and not self.last_app and not self.last_target and not task_sum:
            return user_text
        needs_ctx = (
            bool(_CONTEXT_REF.search(user_text))
            or bool(_FOLLOWUP_LEAD.match(user_text.strip()))
            or len(user_text.split()) <= 6
            or bool(self.task_context.completed_steps)
        )
        if not needs_ctx:
            return user_text
        lines = []
        if self.last_app:
            lines.append(f"Active/last app: {self.last_app}")
        if self.last_target:
            lines.append(f"Last opened/used target: {self.last_target}")
        if task_sum:
            lines.append(task_sum)
        for turn in recent:
            label = "User" if turn.role == "user" else "Assistant"
            lines.append(f"{label}: {turn.text}")
        ctx = "\n".join(lines)
        return f"Conversation context:\n{ctx}\n\nCurrent request: {user_text}"


@dataclass(frozen=True)
class VoiceIntent:
    kind: str  # interrupt | sleep | pause | resume | wake | instant | question | followup | task | clarify
    text: str
    resolved_text: str
    instant_intent: instant.Intent | None = None
    clarification: str = ""


def classify_utterance(
    raw_text: str,
    memory: ConversationMemory,
    *,
    platform: str | None = None,
    active_app: str | None = None,
    now: float | None = None,
) -> VoiceIntent:
    """Classify spoken input into interrupt/sleep/instant/question/followup/task/clarify."""
    stripped, woke = strip_wake_word(raw_text)
    if woke and not stripped:
        return VoiceIntent("wake", raw_text, "")

    text = stripped if woke else raw_text.strip()
    if is_stop(text):
        return VoiceIntent("interrupt", text, text)
    if _SLEEP_PHRASES.match(text):
        return VoiceIntent("sleep", text, text)
    if _PAUSE_PHRASES.match(text):
        return VoiceIntent("pause", text, text)
    if _RESUME_PHRASES.match(text):
        return VoiceIntent("resume", text, text)
    if not woke and is_hallucination_or_filler(text):
        return VoiceIntent("ignore", text, "")

    app_hint = active_app or memory.last_app or None
    followup_m = _FOLLOWUP_LEAD.match(text)
    inst_query = followup_m.group(1).strip() if (followup_m and (memory.recent(now=now) or memory.task_context.current_app)) else text
    inst = instant.match(
        inst_query,
        last_scroll=memory.last_scroll,
        now=now,
        platform=platform,
        app=app_hint,
    )
    if inst is not None:
        return VoiceIntent("instant", text, text, instant_intent=inst)

    if _TOO_AMBIGUOUS.match(text) and not memory.recent(now=now):
        return VoiceIntent(
            "clarify",
            text,
            text,
            clarification=f"What would you like me to {text.lower()}?",
        )

    resolved = memory.context_prompt(text)
    if _QUESTION_START.match(text) or text.endswith("?"):
        return VoiceIntent("question", text, resolved)
    if (_CONTEXT_REF.search(text) or followup_m) and (memory.recent(now=now) or memory.task_context.original_instruction):
        return VoiceIntent("followup", text, resolved)
    return VoiceIntent("task", text, resolved)
