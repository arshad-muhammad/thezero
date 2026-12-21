"""Phase 6: Centralised Observability & Diagnostics Hub for TheZero.

Records bounded, privacy-redacted structured events for:
- Task lifecycle (started, paused, resumed, completed, failed, cancelled)
- Action lifecycle (duration, app, method, verification, recovery attempts, failure reason)
- Correlation IDs linking user turns -> tasks -> actions
- Resource usage snapshots via `capture.scene.process_resource_usage()`

Security: every free-text field is passed through `redact.redact()` and
`memory_store.scan_untrusted_text()` so credentials or raw screen prompts never leak.
"""

from __future__ import annotations

import threading
import time
from collections import Counter, deque
from dataclasses import asdict, dataclass, field
from typing import Any

from .capture.scene import process_resource_usage
from .redact import redact


def _safe_text(val: Any, limit: int = 200) -> str:
    raw = str(val or "")
    scrubbed = redact(raw)
    try:
        from .memory_store import scan_untrusted_text

        scrubbed = scan_untrusted_text(scrubbed)
    except Exception:
        pass
    return scrubbed[:limit]


def _percentile(samples: list[float], pct: float) -> float:
    if not samples:
        return 0.0
    ordered = sorted(samples)
    idx = min(len(ordered) - 1, max(0, int(round((pct / 100.0) * (len(ordered) - 1)))))
    return round(ordered[idx], 2)


@dataclass(frozen=True)
class DiagnosticEvent:
    correlation_id: str
    task_id: str
    action_id: str
    kind: str  # task | action | recovery | security | system
    name: str
    app_id: str = ""
    method: str = ""
    status: str = ""  # ok|verified|failed|skipped_duplicate|blocked_safety|cancelled|timeout|stale_target
    verified: bool = False
    duration_ms: float = 0.0
    attempts: int = 1
    reason: str = ""
    at: float = field(default_factory=time.time)


class DiagnosticsHub:
    """Thread-safe bounded diagnostic ring buffer with aggregate metrics."""

    def __init__(self, *, maxlen: int = 500) -> None:
        self._lock = threading.Lock()
        self._events: deque[DiagnosticEvent] = deque(maxlen=maxlen)
        self._latencies: deque[float] = deque(maxlen=maxlen)
        self._errors: Counter[str] = Counter()
        self._status_counts: Counter[str] = Counter()
        self._recoveries_ok = 0
        self._recoveries_fail = 0
        self._duplicates_skipped = 0
        self._safety_blocks = 0

    def record(
        self,
        *,
        kind: str,
        name: str,
        correlation_id: str = "",
        task_id: str = "",
        action_id: str = "",
        app_id: str = "",
        method: str = "",
        status: str = "ok",
        verified: bool = False,
        duration_ms: float = 0.0,
        attempts: int = 1,
        reason: str = "",
    ) -> DiagnosticEvent:
        ev = DiagnosticEvent(
            correlation_id=_safe_text(correlation_id or task_id, 64),
            task_id=_safe_text(task_id, 64),
            action_id=_safe_text(action_id, 32),
            kind=_safe_text(kind, 24),
            name=_safe_text(name, 80),
            app_id=_safe_text(app_id, 40),
            method=_safe_text(method, 32),
            status=_safe_text(status, 32),
            verified=bool(verified),
            duration_ms=round(max(0.0, float(duration_ms)), 2),
            attempts=max(1, int(attempts)),
            reason=_safe_text(reason, 220),
        )
        with self._lock:
            self._events.append(ev)
            self._status_counts[ev.status] += 1
            if ev.kind == "action":
                if ev.duration_ms > 0:
                    self._latencies.append(ev.duration_ms)
                if ev.status == "skipped_duplicate":
                    self._duplicates_skipped += 1
                elif ev.status == "blocked_safety":
                    self._safety_blocks += 1
                if ev.attempts > 1:
                    if ev.status in {"verified", "ok", "executed_unverified"}:
                        self._recoveries_ok += 1
                    else:
                        self._recoveries_fail += 1
                if ev.status in {"failed", "timeout", "stale_target"} and ev.reason:
                    self._errors[ev.reason[:80]] += 1
        return ev

    def recent(self, limit: int = 50) -> list[dict[str, Any]]:
        with self._lock:
            items = list(self._events)[-max(1, limit) :]
        return [asdict(e) for e in items]

    def summary(self) -> dict[str, Any]:
        with self._lock:
            lats = list(self._latencies)
            total_actions = sum(1 for e in self._events if e.kind == "action")
            verified_actions = sum(1 for e in self._events if e.kind == "action" and e.verified)
            rec_total = self._recoveries_ok + self._recoveries_fail
            top_errors = self._errors.most_common(5)
            status_counts = dict(self._status_counts)
            dups = self._duplicates_skipped
            blocks = self._safety_blocks
            rec_ok = self._recoveries_ok
        resources = process_resource_usage()
        return {
            "total_events": len(status_counts) and sum(status_counts.values()),
            "total_actions": total_actions,
            "verified_actions": verified_actions,
            "verification_rate": round(verified_actions / max(1, total_actions), 3) if total_actions else 1.0,
            "duplicates_skipped": dups,
            "safety_blocks": blocks,
            "recoveries_succeeded": rec_ok,
            "recovery_success_rate": round(rec_ok / max(1, rec_total), 3) if rec_total else 1.0,
            "latency_p50_ms": _percentile(lats, 50),
            "latency_p95_ms": _percentile(lats, 95),
            "status_counts": status_counts,
            "top_errors": [{"reason": r, "count": c} for r, c in top_errors],
            "resources": resources,
        }


_GLOBAL_DIAGNOSTICS = DiagnosticsHub()


def global_diagnostics() -> DiagnosticsHub:
    """Return the shared process-wide DiagnosticsHub instance."""
    return _GLOBAL_DIAGNOSTICS
