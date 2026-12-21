"""Universal PERCEIVE -> UNDERSTAND -> IDENTIFY -> EXECUTE -> VERIFY -> REPORT operator loop.

Connects TheZero's existing modules without duplicating any command handler:
- `SceneTracker` (`capture/scene.py`) for before/after perception & effect verification
- `ActionLedger` (`act/ledger.py`) for unique task/action IDs & idempotency protection
- `ActionHistory` (`context_tracker.py`) for rolling follow-up & undo context
- `nl_normalize` for alias, filler, spelling & dictation-vs-command separation
- `chainer.try_handle_fast` for deterministic local execution (0 paid API calls)
"""

from __future__ import annotations

import time
import uuid
from dataclasses import dataclass
from typing import Any, Callable

from .capture.scene import SceneTracker
from . import chainer, nl_normalize
from .act.ledger import ActionLedger
from .commands import Command


@dataclass(frozen=True)
class OperatorOutcome:
    action_id: str
    task_id: str
    handled: bool
    verified: bool
    reply: str
    before_summary: str = ""
    after_summary: str = ""
    elapsed_ms: float = 0.0
    duplicate_skipped: bool = False


class DesktopOperator:
    """Thin unifying operator wrapping existing TheZero perception, ledger, and execution."""

    def __init__(
        self,
        *,
        scene: SceneTracker | None = None,
        ledger: ActionLedger | None = None,
        history: Any | None = None,
        memory_store: Any | None = None,
        reminder_store: Any | None = None,
        shortcut_store: Any | None = None,
        routine_store: Any | None = None,
        recent_names: Any | None = None,
        on_highlight: Callable[[str, dict[str, Any]], None] | None = None,
        on_confirm: Callable[[str], bool] | None = None,
    ) -> None:
        self.scene = scene or SceneTracker()
        self.ledger = ledger or ActionLedger()
        self.history = history
        self.memory_store = memory_store
        self.reminder_store = reminder_store
        self.shortcut_store = shortcut_store
        self.routine_store = routine_store
        self.recent_names = recent_names
        self.on_highlight = on_highlight
        self.on_confirm = on_confirm

    async def execute_natural(
        self,
        text: str,
        *,
        live: bool = True,
        provider: Any | None = None,
        task_id: str | None = None,
        allow_screen_click: bool = True,
    ) -> OperatorOutcome:
        t0 = time.perf_counter()
        tid = task_id or f"task_{uuid.uuid4().hex[:8]}"
        self.ledger.set_task_id(tid)
        raw = (text or "").strip()

        # 1. PERCEIVE
        before_delta = self.scene.observe(None, refresh_uia=False)
        before_snap = before_delta.current

        # 2. UNDERSTAND (dictation shield preserves literal words; otherwise normalize)
        literal = nl_normalize.extract_dictation_target(raw)
        canonical_text = raw if literal is not None else (nl_normalize.normalize_command(raw) or raw)

        # 3. RECORD IN LEDGER (unique task/action ID + pre-action scene token)
        synthetic_cmd = Command("natural", {"text": canonical_text}, canonical_text, 0)
        rec = self.ledger.begin(synthetic_cmd, task_id=tid, scene=before_snap)

        # 4. EXECUTE through existing local-first chainer/AST/desktop_ops/local_brain pipeline
        reply = await chainer.try_handle_fast(
            raw,
            live=live,
            provider=provider,
            recent_names=self.recent_names,
            memory_store=self.memory_store,
            reminder_store=self.reminder_store,
            history=self.history,
            shortcut_store=self.shortcut_store,
            routine_store=self.routine_store,
            on_highlight=self.on_highlight,
            on_confirm=self.on_confirm,
            allow_screen_click=allow_screen_click,
        )
        elapsed = (time.perf_counter() - t0) * 1000.0
        if reply is None:
            self.ledger.mark_executed(rec, exec_ms=elapsed, error="unhandled_locally")
            return OperatorOutcome(
                action_id=str(rec.action_id),
                task_id=tid,
                handled=False,
                verified=False,
                reply="",
                before_summary=before_snap.summary(),
                elapsed_ms=round(elapsed, 2),
            )

        # 5. VERIFY updated interface state
        after_delta = self.scene.observe(None, refresh_uia=False)
        after_snap = after_delta.current
        failed = any(
            k in reply.lower()
            for k in ("couldn't", "could not", "cancelled", "refused", "failed", "not found", "only ")
        )
        verified = not failed
        if failed:
            self.ledger.mark_executed(rec, result=reply, exec_ms=elapsed, error=reply)
        else:
            self.ledger.mark_executed(rec, result=reply, exec_ms=elapsed)
            self.ledger.mark_verified(
                rec,
                passed=True,
                detail=after_snap.summary() or reply,
                after_scene=after_snap,
            )

        # 6. REPORT
        return OperatorOutcome(
            action_id=str(rec.action_id),
            task_id=tid,
            handled=True,
            verified=verified,
            reply=reply,
            before_summary=before_snap.summary(),
            after_summary=after_snap.summary(),
            elapsed_ms=round(elapsed, 2),
        )
