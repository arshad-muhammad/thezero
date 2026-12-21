"""Hybrid speech-to-text with local privacy boundary, automatic failover, and transcript stabilization."""

from __future__ import annotations

import asyncio
import re
import time
from dataclasses import dataclass, field

from ..config import Config, split_spec
from . import local_speech
from .stt import LOCAL_VENDOR, STT, make_stt, missing_key
from .utterance import clean_transcript
from .voice import stt_failure_reason


def is_local_spec(spec: str) -> bool:
    """True when an STT spec stays entirely on this machine."""
    vendor, _ = split_spec(spec or "")
    return local_speech.is_local(spec or "") or vendor in {LOCAL_VENDOR, "fake", "sapi", "windows-local"}

_TRAILING_CONTINUATION = frozenset(
    {
        # Conjunctions, prepositions, articles, possessives
        "and",
        "then",
        "or",
        "but",
        "so",
        "to",
        "for",
        "with",
        "in",
        "on",
        "at",
        "from",
        "of",
        "about",
        "into",
        "the",
        "a",
        "an",
        "that",
        "this",
        "my",
        "your",
        # Thinking fillers (user is mid-sentence deciding what to say)
        "uh",
        "um",
        "erm",
        "er",
        "hmm",
        "like",
        "well",
        # Unfinished action verbs awaiting their target
        "open",
        "launch",
        "click",
        "tap",
        "search",
        "find",
        "google",
        "play",
        "move",
        "put",
        "snap",
        "type",
        "write",
        "switch",
        "close",
        "remind",
        "remember",
        "go",
        "show",
        "tell",
        "read",
        "scroll",
    }
)
_DUP_PHRASE = re.compile(r"\b(\w+(?:\s+\w+){0,3})\s+\1\b", re.I)


def looks_incomplete(text: str) -> bool:
    """True when a live partial ends on a conjunction, filler, or unfinished action verb."""
    cleaned = clean_transcript(text).strip()
    if not cleaned:
        return False
    if cleaned.endswith((",", "...", "…", "-")):
        return True
    last = re.sub(r"[^\w'-]", "", cleaned.split()[-1]).lower()
    return last in _TRAILING_CONTINUATION


def normalize_transcript(text: str) -> str:
    """Clean tags and collapse adjacent exact duplicate words/short phrases."""
    s = clean_transcript(text)
    if not s:
        return ""
    for _ in range(3):
        collapsed = _DUP_PHRASE.sub(r"\1", s)
        if collapsed == s:
            break
        s = collapsed
    return " ".join(s.split())


@dataclass
class TranscriptStabilizer:
    """Deduplicates overlapping partial/final transcripts across turns."""

    dedup_window_s: float = 2.5
    _last_final_norm: str = ""
    _last_final_t: float = 0.0
    _last_partial: str = ""

    def accept_partial(self, raw: str) -> str | None:
        text = normalize_transcript(raw)
        if not text or text == self._last_partial:
            return None
        self._last_partial = text
        return text

    def accept_final(self, raw: str, *, now: float | None = None) -> str | None:
        self._last_partial = ""
        text = normalize_transcript(raw)
        if not text:
            return None
        t = time.monotonic() if now is None else now
        norm = text.lower()
        if norm == self._last_final_norm and (t - self._last_final_t) < self.dedup_window_s:
            return None
        self._last_final_norm = norm
        self._last_final_t = t
        return text

    def reset_partial(self) -> None:
        self._last_partial = ""


@dataclass
class STTResult:
    text: str
    backend: str
    used_fallback: bool = False
    recovered: bool = False
    warning: str = ""


def discover_local_stt(cfg: Config) -> STT | None:
    """Return the best ready local STT backend (installed ONNX first, else built-in Windows Speech)."""
    for model_spec in ("parakeet:v3", "canary:180m-flash", "whisper:small", "whisper:turbo"):
        try:
            if local_speech.problem(model_spec) is None and local_speech.installed(model_spec):
                return make_stt(model_spec, cfg)
        except Exception:
            continue
    from .windows_stt import WindowsOfflineSTT, available

    if available():
        return WindowsOfflineSTT()
    return None


def _is_retryable(exc: BaseException) -> bool:
    import httpx

    if isinstance(exc, (httpx.TimeoutException, httpx.ConnectError, httpx.TransportError)):
        return True
    msg = str(exc)
    return any(code in msg for code in ("HTTP 429", "HTTP 500", "HTTP 502", "HTTP 503", "HTTP 504"))


@dataclass
class HybridSTT:
    """Coordinates local-only ambient checks with resilient cloud/local transcription."""

    primary: STT
    fallback: STT | None = None
    allow_cloud_in_active: bool = True
    degraded: bool = False
    degraded_reason: str = ""
    last_recovery_probe_t: float = 0.0
    recovery_interval_s: float = 30.0
    _lock: asyncio.Lock = field(default_factory=asyncio.Lock)

    @property
    def primary_is_local(self) -> bool:
        return is_local_spec(self.primary.name) or split_spec(self.primary.name)[0] == "fake"

    def local_backend(self) -> STT | None:
        if self.primary_is_local:
            return self.primary
        if self.fallback is not None and (
            is_local_spec(self.fallback.name) or split_spec(self.fallback.name)[0] == "fake"
        ):
            return self.fallback
        return None

    async def transcribe(self, pcm: bytes, rate: int, *, allow_cloud: bool = True) -> STTResult:
        """Transcribe PCM16 audio. Never sends ambient audio (`allow_cloud=False`) to cloud."""
        if not allow_cloud and not self.primary_is_local:
            local = self.local_backend()
            if local is None:
                return STTResult("", backend="local-vad-only")
            text = normalize_transcript(await local.transcribe(pcm, rate))
            return STTResult(text, backend=local.name)

        use_cloud = self.allow_cloud_in_active and allow_cloud
        if not use_cloud and not self.primary_is_local:
            local = self.local_backend()
            if local is None:
                raise RuntimeError("Cloud STT is disabled and no local speech model is installed.")
            text = normalize_transcript(await local.transcribe(pcm, rate))
            return STTResult(text, backend=local.name)

        if self.degraded and self.fallback is not None:
            now = time.monotonic()
            if now - self.last_recovery_probe_t < self.recovery_interval_s:
                text = normalize_transcript(await self.fallback.transcribe(pcm, rate))
                return STTResult(text, backend=self.fallback.name, used_fallback=True)
            self.last_recovery_probe_t = now

        if missing_key(self.primary):
            if self.fallback is not None:
                text = normalize_transcript(await self.fallback.transcribe(pcm, rate))
                self.degraded = True
                self.degraded_reason = "missing key"
                return STTResult(
                    text,
                    backend=self.fallback.name,
                    used_fallback=True,
                    warning=f"{self.primary.name} has no key; using {self.fallback.name}",
                )
            raise RuntimeError(f"Missing API key for {self.primary.name}")

        async with self._lock:
            last_exc: Exception | None = None
            attempts = 2 if not self.degraded else 1
            for attempt in range(attempts):
                try:
                    raw = await self.primary.transcribe(pcm, rate)
                    was_degraded = self.degraded
                    self.degraded = False
                    self.degraded_reason = ""
                    return STTResult(
                        normalize_transcript(raw),
                        backend=self.primary.name,
                        recovered=was_degraded,
                    )
                except Exception as exc:
                    last_exc = exc
                    if attempt == 0 and _is_retryable(exc):
                        await asyncio.sleep(0.15)
                        continue
                    break

            assert last_exc is not None
            reason = stt_failure_reason(last_exc)
            if self.fallback is not None:
                self.degraded = True
                self.degraded_reason = reason
                self.last_recovery_probe_t = time.monotonic()
                raw_fb = await self.fallback.transcribe(pcm, rate)
                return STTResult(
                    normalize_transcript(raw_fb),
                    backend=self.fallback.name,
                    used_fallback=True,
                    warning=f"{self.primary.name} failed ({reason}); switched to {self.fallback.name}",
                )
            raise last_exc
