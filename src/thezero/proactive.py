"""Phase 9: Proactive Intelligence, Event Monitoring & Background Agent.

Operates independently of the foreground conversation loop without taking over
keyboard or mouse. Reuses existing TheZero infrastructure:
- `diagnostics.DiagnosticsHub` & `capture.scene.process_resource_usage()`
- `redact.redact()` & `memory_store.scan_untrusted_text()` for untrusted event payloads
- Does not create duplicate reminders/timers (pairs with existing `reminders.ReminderStore`)
"""

from __future__ import annotations

import threading
import time
import uuid
from collections import deque
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import asdict, dataclass, field
from typing import Any, Callable

from .capture.scene import process_resource_usage
from .diagnostics import DiagnosticsHub, global_diagnostics
from .memory_store import scan_untrusted_text
from .redact import redact

_PRIORITIES = ("critical", "important", "informational", "silent")
_ACTIVITY_STATES = frozenset({"speaking", "typing", "working", "idle", "away", "meeting"})


def _clean_external(text: str, limit: int = 240) -> str:
    return scan_untrusted_text(redact(str(text or "")))[:limit]


@dataclass(frozen=True)
class AppEvent:
    event_id: str
    kind: str  # app_opened|app_closed|file_created|download_completed|build_failed|server_stopped|task_completed|task_failed|schedule_triggered|notification
    source_app: str
    title: str
    detail: str = ""
    priority: str = "informational"
    dedup_key: str = ""
    at: float = field(default_factory=time.time)


@dataclass
class Notification:
    notification_id: str
    priority: str  # critical|important|informational|silent
    title: str
    body: str
    suggestion: str = ""
    source_event_id: str = ""
    dedup_key: str = ""
    speak_allowed: bool = False
    status: str = "pending"  # pending|delivered|dismissed|snoozed
    snooze_until: float = 0.0
    created_at: float = field(default_factory=time.time)


@dataclass
class BackgroundTask:
    task_id: str
    name: str
    owner: str = "agent"
    status: str = "queued"  # queued|running|paused|completed|failed|cancelled
    progress: float = 0.0
    result: Any = None
    error: str = ""
    interactive: bool = False  # Background tasks must never acquire mouse/keyboard
    created_at: float = field(default_factory=time.time)
    updated_at: float = field(default_factory=time.time)
    cancel_event: threading.Event = field(default_factory=threading.Event, repr=False)
    pause_event: threading.Event = field(default_factory=threading.Event, repr=False)

    def public_dict(self) -> dict[str, Any]:
        return {
            "task_id": self.task_id,
            "name": self.name,
            "owner": self.owner,
            "status": self.status,
            "progress": round(self.progress, 3),
            "error": self.error,
            "interactive": self.interactive,
            "created_at": self.created_at,
            "updated_at": self.updated_at,
        }


@dataclass
class RecurringSchedule:
    schedule_id: str
    name: str
    interval_s: float
    callback: Callable[[], Any] = field(repr=False)
    next_run_at: float = 0.0
    last_run_at: float = 0.0
    paused: bool = False
    run_count: int = 0
    missed_runs: int = 0

    def public_dict(self) -> dict[str, Any]:
        return {
            "schedule_id": self.schedule_id,
            "name": self.name,
            "interval_s": self.interval_s,
            "next_run_at": self.next_run_at,
            "last_run_at": self.last_run_at,
            "paused": self.paused,
            "run_count": self.run_count,
            "missed_runs": self.missed_runs,
        }


def _default_suggestion(ev: AppEvent) -> tuple[str, str, str]:
    """Return `(priority, body, suggestion)` grounded strictly in the observed event."""
    if ev.kind == "build_failed":
        return "important", f"Build failed in {ev.source_app}: {ev.title}", "Your build failed. Want me to inspect the error?"
    if ev.kind == "download_completed":
        return "informational", f"Download completed: {ev.title}", "The download is complete. Would you like me to organise it?"
    if ev.kind == "server_stopped":
        return "important", f"Development server stopped: {ev.title}", "The dev server stopped. Want me to check why?"
    if ev.kind == "task_failed":
        return "critical", f"Background task failed: {ev.title}", "A background task failed. Want me to inspect the error?"
    if ev.kind == "task_completed":
        return "important", f"Task complete: {ev.title}", "The background task is complete and ready to review."
    if ev.kind == "app_closed":
        return "silent", f"{ev.source_app} closed.", ""
    if ev.kind == "file_created":
        return "silent", f"File created: {ev.title}", ""
    return (ev.priority if ev.priority in _PRIORITIES else "informational"), ev.title, ""


class ProactiveAgent:
    """Permission-gated background agent, event bus, notification ranker & scheduler."""

    def __init__(
        self,
        *,
        diagnostics: DiagnosticsHub | None = None,
        max_workers: int = 3,
        dedup_ttl_s: float = 120.0,
        quiet_mode: bool = False,
        on_notification: Callable[[Notification], None] | None = None,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self.diagnostics = diagnostics or global_diagnostics()
        self.max_workers = max(1, min(6, int(max_workers)))
        self.dedup_ttl_s = max(1.0, float(dedup_ttl_s))
        self.quiet_mode = bool(quiet_mode)
        self.on_notification = on_notification
        self._clock = clock

        self._lock = threading.RLock()
        self._started = False
        self._paused = False
        self._activity_state = "working"
        self._allowed_apps: set[str] = {"system", "thezero"}
        self._subscribers: dict[str, list[Callable[[AppEvent], None]]] = {}
        self._events: deque[AppEvent] = deque(maxlen=250)
        self._seen_dedup: dict[str, float] = {}
        self._dismissed_keys: set[str] = set()
        self._notifications: deque[Notification] = deque(maxlen=150)
        self._tasks: dict[str, BackgroundTask] = {}
        self._futures: dict[str, Future[Any]] = {}
        self._schedules: dict[str, RecurringSchedule] = {}
        self._executor: ThreadPoolExecutor | None = None
        self._sched_stop = threading.Event()
        self._sched_thread: threading.Thread | None = None

    # ── Lifecycle ──────────────────────────────────────────────────────────────

    def start(self, *, run_scheduler: bool = True) -> "ProactiveAgent":
        with self._lock:
            if self._started:
                return self
            self._started = True
            self._executor = ThreadPoolExecutor(max_workers=self.max_workers, thread_name_prefix="thezero-bg")
            self._sched_stop.clear()
            if run_scheduler:
                self._sched_thread = threading.Thread(target=self._scheduler_loop, name="thezero-sched", daemon=True)
                self._sched_thread.start()
        return self

    def shutdown(self, *, wait: bool = False) -> None:
        self.stop_all()
        self._sched_stop.set()
        with self._lock:
            ex = self._executor
            self._executor = None
            th = self._sched_thread
            self._sched_thread = None
            self._started = False
        if th is not None:
            th.join(timeout=1.0)
        if ex is not None:
            ex.shutdown(wait=wait, cancel_futures=True)

    @property
    def is_running(self) -> bool:
        return self._started

    @property
    def is_paused(self) -> bool:
        return self._paused

    def pause_all(self) -> None:
        with self._lock:
            self._paused = True
            for t in self._tasks.values():
                if t.status == "running":
                    t.pause_event.set()
                    t.status = "paused"
                    t.updated_at = self._clock()

    def resume_all(self) -> None:
        with self._lock:
            self._paused = False
            for t in self._tasks.values():
                if t.status == "paused":
                    t.pause_event.clear()
                    t.status = "running"
                    t.updated_at = self._clock()

    # ── Permissions & activity awareness ───────────────────────────────────────

    def allow_app(self, app_id: str) -> None:
        key = (app_id or "").strip().lower()
        if key:
            with self._lock:
                self._allowed_apps.add(key)

    def revoke_app(self, app_id: str) -> None:
        key = (app_id or "").strip().lower()
        with self._lock:
            self._allowed_apps.discard(key)

    def monitored_apps(self) -> list[str]:
        with self._lock:
            return sorted(self._allowed_apps)

    def set_activity_state(self, state: str) -> None:
        s = (state or "").strip().lower()
        if s in _ACTIVITY_STATES:
            with self._lock:
                self._activity_state = s

    def set_quiet_mode(self, quiet: bool) -> None:
        with self._lock:
            self.quiet_mode = bool(quiet)

    # ── Event bus & proactive notifications ────────────────────────────────────

    def subscribe(self, event_kind: str, callback: Callable[[AppEvent], None]) -> None:
        key = (event_kind or "*").strip().lower()
        with self._lock:
            self._subscribers.setdefault(key, []).append(callback)

    def _should_speak(self, priority: str) -> bool:
        if self.quiet_mode or self._activity_state in {"meeting", "speaking", "typing"}:
            return False
        return priority == "critical"

    def ingest_event(
        self,
        kind: str,
        *,
        source_app: str,
        title: str,
        detail: str = "",
        priority: str = "informational",
        dedup_key: str = "",
    ) -> Notification | None:
        """Process one observed event; enforces app permission, dedup, and dismissed-key suppression."""
        src = (source_app or "").strip().lower()
        now = self._clock()
        with self._lock:
            if src not in self._allowed_apps:
                return None  # Unapproved app/source silently dropped
            dkey = (dedup_key or f"{kind}:{src}:{title}").strip().lower()
            if dkey in self._dismissed_keys:
                return None
            # Prune expired dedup cache
            self._seen_dedup = {k: ts for k, ts in self._seen_dedup.items() if (now - ts) < self.dedup_ttl_s}
            if dkey in self._seen_dedup:
                return None
            self._seen_dedup[dkey] = now

            ev = AppEvent(
                event_id=f"ev_{uuid.uuid4().hex[:8]}",
                kind=kind.strip().lower(),
                source_app=src,
                title=_clean_external(title, 160),
                detail=_clean_external(detail, 240),
                priority=priority if priority in _PRIORITIES else "informational",
                dedup_key=dkey,
                at=now,
            )
            self._events.append(ev)
            subs = list(self._subscribers.get(ev.kind, [])) + list(self._subscribers.get("*", []))

        for cb in subs:
            try:
                cb(ev)
            except Exception:
                pass

        auto_prio, body, suggestion = _default_suggestion(ev)
        # Preserve caller override if explicitly more urgent
        eff_prio = auto_prio if _PRIORITIES.index(auto_prio) <= _PRIORITIES.index(ev.priority) else ev.priority
        notif = Notification(
            notification_id=f"nt_{uuid.uuid4().hex[:8]}",
            priority=eff_prio,
            title=ev.title,
            body=body,
            suggestion=suggestion,
            source_event_id=ev.event_id,
            dedup_key=dkey,
            speak_allowed=self._should_speak(eff_prio),
            status="delivered" if eff_prio != "silent" else "pending",
            created_at=now,
        )
        with self._lock:
            self._notifications.append(notif)
        self.diagnostics.record(
            kind="system",
            name=f"proactive_{ev.kind}",
            app_id=ev.source_app,
            status="ok",
            reason=f"{eff_prio}: {ev.title[:80]}",
        )
        if eff_prio != "silent" and not self._paused and self.on_notification is not None:
            try:
                self.on_notification(notif)
            except Exception:
                pass
        return notif

    def dismiss_notification(self, notification_id: str) -> bool:
        with self._lock:
            for n in self._notifications:
                if n.notification_id == notification_id:
                    n.status = "dismissed"
                    if n.dedup_key:
                        self._dismissed_keys.add(n.dedup_key)
                    return True
        return False

    def snooze_notification(self, notification_id: str, duration_s: float = 300.0) -> bool:
        with self._lock:
            for n in self._notifications:
                if n.notification_id == notification_id:
                    n.status = "snoozed"
                    n.snooze_until = self._clock() + max(5.0, float(duration_s))
                    return True
        return False

    def recent_notifications(self, *, limit: int = 30) -> list[dict[str, Any]]:
        with self._lock:
            items = list(self._notifications)[-max(1, limit) :]
        return [asdict(n) for n in items]

    # ── Non-interactive background task runner ─────────────────────────────────

    def submit_task(
        self,
        name: str,
        fn: Callable[[threading.Event, threading.Event, Callable[[float], None]], Any],
        *,
        owner: str = "agent",
    ) -> BackgroundTask:
        """Queue a non-interactive background job (never acquires mouse/keyboard)."""
        if not self._started or self._executor is None:
            self.start(run_scheduler=False)
        task = BackgroundTask(
            task_id=f"bg_{uuid.uuid4().hex[:8]}",
            name=name.strip(),
            owner=owner,
            status="paused" if self._paused else "running",
            interactive=False,
            created_at=self._clock(),
            updated_at=self._clock(),
        )
        if self._paused:
            task.pause_event.set()

        def _report(val: float) -> None:
            task.progress = max(0.0, min(1.0, float(val)))
            task.updated_at = self._clock()

        def _runner() -> None:
            try:
                if task.cancel_event.is_set():
                    task.status = "cancelled"
                    return
                res = fn(task.cancel_event, task.pause_event, _report)
                if task.cancel_event.is_set():
                    task.status = "cancelled"
                else:
                    task.result = res
                    task.progress = 1.0
                    task.status = "completed"
                    self.ingest_event(
                        "task_completed",
                        source_app="thezero",
                        title=task.name,
                        priority="important",
                        dedup_key=f"done:{task.task_id}",
                    )
            except Exception as exc:
                if task.cancel_event.is_set():
                    task.status = "cancelled"
                else:
                    task.status = "failed"
                    task.error = _clean_external(str(exc), 200)
                    self.ingest_event(
                        "task_failed",
                        source_app="thezero",
                        title=task.name,
                        detail=task.error,
                        priority="critical",
                        dedup_key=f"fail:{task.task_id}",
                    )
            finally:
                task.updated_at = self._clock()

        with self._lock:
            self._tasks[task.task_id] = task
            assert self._executor is not None
            self._futures[task.task_id] = self._executor.submit(_runner)
        return task

    def cancel_task(self, task_id: str) -> bool:
        with self._lock:
            t = self._tasks.get(task_id)
            if t is None:
                return False
            t.cancel_event.set()
            if t.status in {"queued", "running", "paused"}:
                t.status = "cancelled"
                t.updated_at = self._clock()
            fut = self._futures.get(task_id)
            if fut is not None:
                fut.cancel()
            return True

    def stop_all(self) -> int:
        count = 0
        with self._lock:
            for tid, t in list(self._tasks.items()):
                if t.status in {"queued", "running", "paused"}:
                    t.cancel_event.set()
                    t.status = "cancelled"
                    t.updated_at = self._clock()
                    fut = self._futures.get(tid)
                    if fut is not None:
                        fut.cancel()
                    count += 1
        return count

    def get_task(self, task_id: str) -> BackgroundTask | None:
        with self._lock:
            return self._tasks.get(task_id)

    # ── User-authorized recurring schedules ────────────────────────────────────

    def add_schedule(
        self,
        name: str,
        interval_s: float,
        callback: Callable[[], Any],
        *,
        authorized: bool = False,
    ) -> RecurringSchedule | None:
        """Register a recurring schedule ONLY when explicitly authorized by the user."""
        if not authorized:
            return None
        iv = max(1.0, float(interval_s))
        now = self._clock()
        sched = RecurringSchedule(
            schedule_id=f"sch_{uuid.uuid4().hex[:8]}",
            name=name.strip(),
            interval_s=iv,
            callback=callback,
            next_run_at=now + iv,
        )
        with self._lock:
            self._schedules[sched.schedule_id] = sched
        return sched

    def pause_schedule(self, schedule_id: str, paused: bool) -> bool:
        with self._lock:
            s = self._schedules.get(schedule_id)
            if s is None:
                return False
            s.paused = bool(paused)
            return True

    def delete_schedule(self, schedule_id: str) -> bool:
        with self._lock:
            return self._schedules.pop(schedule_id, None) is not None

    def tick_schedules(self, *, now: float | None = None) -> int:
        """Run any due recurring schedules once (records missed runs instead of burst-firing)."""
        cur = self._clock() if now is None else float(now)
        if self._paused:
            return 0
        due: list[RecurringSchedule] = []
        with self._lock:
            for s in self._schedules.values():
                if not s.paused and cur >= s.next_run_at:
                    late = int((cur - s.next_run_at) // s.interval_s)
                    if late > 0:
                        s.missed_runs += late
                    s.next_run_at = cur + s.interval_s
                    s.last_run_at = cur
                    s.run_count += 1
                    due.append(s)
        for s in due:
            try:
                s.callback()
                self.ingest_event(
                    "schedule_triggered",
                    source_app="thezero",
                    title=s.name,
                    priority="informational",
                    dedup_key=f"sch:{s.schedule_id}:{s.run_count}",
                )
            except Exception as exc:
                self.ingest_event(
                    "task_failed",
                    source_app="thezero",
                    title=f"Schedule {s.name}",
                    detail=str(exc),
                    priority="critical",
                    dedup_key=f"sch_fail:{s.schedule_id}:{s.run_count}",
                )
        return len(due)

    def _scheduler_loop(self) -> None:
        while not self._sched_stop.wait(timeout=0.5):
            try:
                self.tick_schedules()
            except Exception:
                pass

    # ── Control Center snapshot ────────────────────────────────────────────────

    def status_snapshot(self) -> dict[str, Any]:
        with self._lock:
            tasks = [t.public_dict() for t in self._tasks.values()]
            schedules = [s.public_dict() for s in self._schedules.values()]
            subs = {k: len(v) for k, v in self._subscribers.items()}
            apps = sorted(self._allowed_apps)
            activity = self._activity_state
            paused = self._paused
            quiet = self.quiet_mode
            event_count = len(self._events)
        return {
            "running": self._started,
            "paused": paused,
            "quiet_mode": quiet,
            "activity_state": activity,
            "monitored_apps": apps,
            "subscriptions": subs,
            "active_tasks": tasks,
            "schedules": schedules,
            "recent_notifications": self.recent_notifications(limit=25),
            "event_count": event_count,
            "resources": process_resource_usage(),
        }


_GLOBAL_AGENT = ProactiveAgent()


def global_proactive_agent() -> ProactiveAgent:
    return _GLOBAL_AGENT
