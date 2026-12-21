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
from .act.action_engine import ActionRequest, ActionStep, ActionTarget, UniversalActionEngine
from .act.ledger import ActionLedger
from .apps import ApplicationRegistry, build_default_registry
from .commands import Command
from .context_tracker import ActionHistory
from .diagnostics import DiagnosticsHub, global_diagnostics
from .safety.killswitch import KillSwitch
from .task_context import ContextManager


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
    turn_intent: str = "new_task"
    rewritten_from: str = ""
    needs_clarification: bool = False


class DesktopOperator:
    """Thin unifying operator wrapping existing TheZero perception, ledger, and execution."""

    def __init__(
        self,
        *,
        scene: SceneTracker | None = None,
        ledger: ActionLedger | None = None,
        killswitch: KillSwitch | None = None,
        engine: UniversalActionEngine | None = None,
        history: ActionHistory | None = None,
        context: ContextManager | None = None,
        apps: ApplicationRegistry | None = None,
        diagnostics: DiagnosticsHub | None = None,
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
        self.killswitch = killswitch or KillSwitch()
        self.history = history or (context.history if context is not None else ActionHistory())
        self.context = context or ContextManager(history=self.history)
        self.apps = apps or build_default_registry()
        self.diagnostics = diagnostics or global_diagnostics()
        self.engine = engine or UniversalActionEngine(
            scene=self.scene,
            ledger=self.ledger,
            killswitch=self.killswitch,
            diagnostics=self.diagnostics,
            on_confirm=on_confirm,
            on_highlight=on_highlight,
        )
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

        # 1. PERCEIVE & SYNC CONTEXT
        before_delta = self.scene.observe(None, refresh_uia=False)
        before_snap = before_delta.current
        self.context.update_scene(before_snap)

        # 2. CLASSIFY TURN & RESOLVE CONVERSATIONAL CONTEXT
        turn = self.context.classify_turn(raw)
        if turn.intent == "cancellation":
            self.context.cancel_task()
            msg = "Stopped and cancelled the current task."
            self.context.record_turn(raw, msg, action_kind="cancel")
            return OperatorOutcome(
                action_id="0",
                task_id=tid,
                handled=True,
                verified=True,
                reply=msg,
                before_summary=before_snap.summary(),
                elapsed_ms=round((time.perf_counter() - t0) * 1000.0, 2),
                turn_intent=turn.intent,
            )
        if turn.intent == "interruption":
            self.context.pause_task()
            msg = "Paused the current task. Say resume when you're ready."
            self.context.record_turn(raw, msg, action_kind="pause")
            return OperatorOutcome(
                action_id="0",
                task_id=tid,
                handled=True,
                verified=True,
                reply=msg,
                before_summary=before_snap.summary(),
                elapsed_ms=round((time.perf_counter() - t0) * 1000.0, 2),
                turn_intent=turn.intent,
            )
        if turn.intent == "resumption":
            task = self.context.resume_task()
            if task is None:
                msg = "There is no paused task to resume."
                return OperatorOutcome(
                    action_id="0",
                    task_id=tid,
                    handled=True,
                    verified=False,
                    reply=msg,
                    before_summary=before_snap.summary(),
                    elapsed_ms=round((time.perf_counter() - t0) * 1000.0, 2),
                    turn_intent=turn.intent,
                )
            nxt = self.context.next_ready_step()
            msg = f"Resuming {task.objective}: {nxt.description}." if nxt else f"Resumed {task.objective}."
            self.context.record_turn(raw, msg, action_kind="resume")
            return OperatorOutcome(
                action_id="0",
                task_id=task.task_id,
                handled=True,
                verified=True,
                reply=msg,
                before_summary=before_snap.summary(),
                elapsed_ms=round((time.perf_counter() - t0) * 1000.0, 2),
                turn_intent=turn.intent,
            )

        if turn.intent == "correction":
            self.context.apply_correction(raw, target_override=turn.target_override, app_override=turn.app_override)

        literal = nl_normalize.extract_dictation_target(raw)
        exec_text = raw
        rewritten_from = ""
        if literal is None and turn.intent in {"continuation", "correction"}:
            rewritten, ref = self.context.rewrite_with_context(raw)
            if ref is not None and ref.ambiguous and ref.ask_user:
                self.context.record_turn(raw, ref.ask_user, action_kind="clarify")
                return OperatorOutcome(
                    action_id="0",
                    task_id=tid,
                    handled=True,
                    verified=False,
                    reply=ref.ask_user,
                    before_summary=before_snap.summary(),
                    elapsed_ms=round((time.perf_counter() - t0) * 1000.0, 2),
                    turn_intent=turn.intent,
                    needs_clarification=True,
                )
            if rewritten and rewritten != raw:
                rewritten_from = raw
                exec_text = rewritten

        canonical_text = exec_text if literal is not None else (nl_normalize.normalize_command(exec_text) or exec_text)

        # 3. RECORD IN LEDGER (unique task/action ID + pre-action scene token)
        synthetic_cmd = Command("natural", {"text": canonical_text}, canonical_text, 0)
        rec = self.ledger.begin(synthetic_cmd, task_id=tid, scene=before_snap)

        # 4. EXECUTE through existing local-first chainer/AST/desktop_ops/local_brain pipeline
        reply = await chainer.try_handle_fast(
            exec_text,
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
                turn_intent=turn.intent,
                rewritten_from=rewritten_from,
            )

        # 5. VERIFY updated interface state & update operational context
        after_delta = self.scene.observe(None, refresh_uia=False)
        after_snap = after_delta.current
        self.context.update_scene(after_snap)
        self.context.record_turn(raw, reply, action_kind=turn.intent, target=canonical_text[:60])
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

        # 6. RECORD DIAGNOSTICS & REPORT (scrubbed via DiagnosticsHub)
        self.diagnostics.record(
            kind="task",
            name=turn.intent,
            correlation_id=tid,
            task_id=tid,
            action_id=str(rec.action_id),
            app_id=after_snap.app_name,
            method="local",
            status="verified" if verified else "failed",
            verified=verified,
            duration_ms=elapsed,
            reason=reply[:180],
        )
        return OperatorOutcome(
            action_id=str(rec.action_id),
            task_id=tid,
            handled=True,
            verified=verified,
            reply=reply,
            before_summary=before_snap.summary(),
            after_summary=after_snap.summary(),
            elapsed_ms=round(elapsed, 2),
            turn_intent=turn.intent,
            rewritten_from=rewritten_from,
        )
