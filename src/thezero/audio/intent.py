"""Intent classification, wake-word parsing, and multi-turn conversation memory."""

from __future__ import annotations

import re
import time
from collections import deque
from dataclasses import dataclass, field

from .. import instant
from .utterance import is_stop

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
class ConversationMemory:
    """Rolling desktop conversation context for natural follow-up commands."""

    max_turns: int = 12
    ttl_s: float = 1800.0
    turns: deque[ConversationTurn] = field(default_factory=lambda: deque(maxlen=12))
    last_app: str = ""
    last_target: str = ""
    last_command: str = ""
    last_scroll: tuple[float, int, int] | None = None

    def add_user(self, text: str, *, now: float | None = None) -> None:
        self.turns.append(ConversationTurn("user", text, time.monotonic() if now is None else now))

    def add_assistant(self, text: str, *, action: str = "", now: float | None = None) -> None:
        self.turns.append(ConversationTurn("assistant", text, time.monotonic() if now is None else now, action=action))

    def recent(self, *, now: float | None = None) -> list[ConversationTurn]:
        t = time.monotonic() if now is None else now
        return [row for row in self.turns if (t - row.t) <= self.ttl_s]

    def context_prompt(self, user_text: str) -> str:
        """Enrich follow-up utterances with recent conversation & desktop state."""
        recent = self.recent()[-6:]
        if not recent and not self.last_app and not self.last_target:
            return user_text
        needs_ctx = bool(_CONTEXT_REF.search(user_text)) or len(user_text.split()) <= 5
        if not needs_ctx:
            return user_text
        lines = []
        if self.last_app:
            lines.append(f"Active/last app: {self.last_app}")
        if self.last_target:
            lines.append(f"Last opened/used target: {self.last_target}")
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

    app_hint = active_app or memory.last_app or None
    inst = instant.match(
        text,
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
    if _CONTEXT_REF.search(text) and memory.recent(now=now):
        return VoiceIntent("followup", text, resolved)
    return VoiceIntent("task", text, resolved)
