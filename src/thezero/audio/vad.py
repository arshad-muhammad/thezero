"""Energy + acoustic/Silero-ONNX VAD with adaptive noise floor, hangover, and playback ducking.

The utterance ends after `hangover_ms` of silence. A steady sound below the
speech level (a fan or a hum close to the mic) is not silence to an energy
gate, so on its own it would keep the utterance open until it stops or
`max_utterance_s`. Noise escape: once the sound after the speech has stayed
at least `noise_escape_db` under its loudest part and within
`noise_steady_db` of one level for `noise_escape_ms`, the utterance ends
anyway. Speech rises and falls by more than that from syllable to syllable,
so it is never taken for that noise.
"""

from __future__ import annotations

import array
import math
import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable


def rms_dbfs(pcm: bytes) -> float:
    s = array.array("h")
    s.frombytes(pcm[: len(pcm) // 2 * 2])
    if not s:
        return -120.0
    acc = sum(x * x for x in s) / len(s)
    if acc <= 0:
        return -120.0
    return 20 * math.log10(math.sqrt(acc) / 32768.0)


def zero_crossing_rate(pcm: bytes) -> float:
    """Fraction of adjacent sample pairs crossing zero (0.0 .. 1.0)."""
    s = array.array("h")
    s.frombytes(pcm[: len(pcm) // 2 * 2])
    if len(s) < 2:
        return 0.0
    crossings = sum(1 for i in range(1, len(s)) if (s[i - 1] < 0 <= s[i]) or (s[i - 1] >= 0 > s[i]))
    return crossings / (len(s) - 1)


def is_speech_like(pcm: bytes) -> bool:
    """Reject high-frequency/impulsive non-speech clicks while passing speech and tones."""
    s = array.array("h")
    s.frombytes(pcm[: len(pcm) // 2 * 2])
    if len(s) < 16:
        return True
    peak = max(abs(x) for x in s)
    if peak == 0:
        return False
    rms = math.sqrt(sum(x * x for x in s) / len(s))
    crest = peak / max(1.0, rms)
    active = [x for x in s if abs(x) > 50]
    if len(active) < 8:
        return False
    active_cross = sum(1 for i in range(1, len(active)) if (active[i - 1] < 0 <= active[i]) or (active[i - 1] >= 0 > active[i]))
    active_zcr = active_cross / (len(active) - 1)
    # Sharp keyboard clicks / desk knocks have high crest factor + extreme ZCR across active samples.
    if active_zcr > 0.55 and crest > 4.0:
        return False
    # Low-frequency desk thumps, chair bumps, or breath/wind puffs on laptop mics.
    if active_zcr < 0.015 and crest > 3.2:
        return False
    return True


def _default_silero_path() -> Path | None:
    env = os.environ.get("THEZERO_SILERO_VAD_PATH", "").strip()
    if env:
        p = Path(env).expanduser()
        return p if p.is_file() else None
    candidate = Path.home() / ".thezero" / "models" / "silero_vad.onnx"
    return candidate if candidate.is_file() else None


class SileroVAD:
    """Optional local Silero ONNX voice activity detector (16 kHz PCM16, no runtime downloads)."""

    def __init__(self, model_path: str | Path | None = None, *, threshold: float = 0.45) -> None:
        self.threshold = threshold
        self._sess = None
        self._np = None
        self._state = None
        self._sr = None
        self._buf = bytearray()
        path = Path(model_path) if model_path else _default_silero_path()
        if path is None or not path.is_file():
            return
        try:
            import numpy as np
            import onnxruntime as ort

            opts = ort.SessionOptions()
            opts.intra_op_num_threads = 1
            opts.inter_op_num_threads = 1
            self._sess = ort.InferenceSession(str(path), sess_options=opts, providers=["CPUExecutionProvider"])
            self._np = np
            self.reset()
        except Exception:
            self._sess = None
            self._np = None

    @property
    def available(self) -> bool:
        return self._sess is not None

    def reset(self) -> None:
        if self._np is None:
            return
        self._state = self._np.zeros((2, 1, 128), dtype=self._np.float32)
        self._sr = self._np.array(16000, dtype=self._np.int64)
        self._buf.clear()

    def speech_prob(self, pcm: bytes, rate: int = 16000) -> float | None:
        """Return Silero speech probability (0..1) for 16 kHz PCM16, or None if unavailable."""
        if self._sess is None or self._np is None or rate != 16000:
            return None
        self._buf.extend(pcm[: len(pcm) // 2 * 2])
        win_bytes = 512 * 2
        if len(self._buf) < win_bytes:
            return None
        prob = None
        while len(self._buf) >= win_bytes:
            chunk = bytes(self._buf[:win_bytes])
            del self._buf[:win_bytes]
            audio = self._np.frombuffer(chunk, dtype=self._np.int16).astype(self._np.float32) / 32768.0
            inp = audio.reshape(1, 512)
            try:
                out, state = self._sess.run(None, {"input": inp, "state": self._state, "sr": self._sr})
                self._state = state
                prob = float(out[0][0])
            except Exception:
                return None
        return prob


@dataclass
class VADEvent:
    kind: str  # start | speech | end
    pcm: bytes = b""  # whole utterance so far (speech) or final (end)
    t: float = 0.0  # seconds since stream start


@dataclass
class EnergyVAD:
    rate: int = 16000
    margin_db: float = 12.0  # above the noise floor
    min_db: float = -45.0  # absolute floor for speech
    start_ms: int = 90  # speech needed to open
    min_speech_ms: int = 0  # minimum total voiced ms in utterance before emitting `end` (0: off)
    hangover_ms: int = 500  # silence needed to close
    noise_escape_ms: int = 750  # steady noise this long after speech closes too (0: off)
    noise_escape_db: float = 10.0  # at least this far below the loudest speech
    noise_steady_db: float = 6.0  # and within this range of levels the whole time
    max_utterance_s: float = 20.0
    noise_db: float = -60.0
    acoustic_filter: bool = False
    playback_active: Callable[[], bool] | None = None
    playback_duck_db: float = 10.0
    playback_dbfs: Callable[[], float] | None = None
    neural_vad: SileroVAD | None = None
    _voiced_samples: int = 0
    _total_voiced_samples: int = 0
    _silent_samples: int = 0
    _steady_samples: int = 0  # how long the sound has been steady and quiet
    _steady_lo: float = 0.0  # the range of levels in that run
    _steady_hi: float = 0.0
    _peak_db: float = -120.0  # loudest chunk of this utterance
    _active: bool = False
    _buf: bytearray = field(default_factory=bytearray)
    _pre: list[bytes] = field(default_factory=list)
    _total_samples: int = 0

    @property
    def _t(self) -> float:
        return self._total_samples / self.rate

    def _is_voiced(self, pcm: bytes, db: float, ducking: bool) -> bool:
        boost = self.playback_duck_db if ducking else 0.0
        threshold = max(self.min_db + boost, self.noise_db + self.margin_db + boost)
        if ducking and self.playback_dbfs is not None:
            out_db = self.playback_dbfs()
            if out_db > -55.0:
                threshold = max(threshold, out_db + 4.0)
        if db <= threshold:
            return False
        if self.acoustic_filter and not is_speech_like(pcm):
            return False
        if self.neural_vad is not None and self.neural_vad.available:
            p = self.neural_vad.speech_prob(pcm, self.rate)
            if p is not None and p < self.neural_vad.threshold:
                return False
        return True

    def feed(self, pcm: bytes, *, emit_speech: bool = True) -> list[VADEvent]:
        """Process every sample. Callers can skip the growing speech snapshot between partials."""
        # Count PCM16 samples so fractional milliseconds survive across chunks.
        if not pcm:
            return []
        samples = len(pcm) // 2
        self._total_samples += samples
        db = rms_dbfs(pcm)
        ducking = bool(self.playback_active is not None and self.playback_active())
        voiced = self._is_voiced(pcm, db, ducking)
        if not voiced and not self._active and not ducking:
            self.noise_db = 0.95 * self.noise_db + 0.05 * db
        out: list[VADEvent] = []
        if not self._active:
            self._pre = (self._pre + [pcm])[-10:]
            self._voiced_samples = self._voiced_samples + samples if voiced else 0
            self._peak_db = max(self._peak_db, db) if voiced else -120.0
            if self._voiced_samples * 1000 >= self.start_ms * self.rate:
                self._active = True
                self._total_voiced_samples = self._voiced_samples
                self._silent_samples = 0
                self._steady_samples = 0
                self._buf = bytearray(b"".join(self._pre))
                out.append(VADEvent("start", t=self._t))
            return out
        self._buf.extend(pcm)
        if voiced:
            self._peak_db = max(self._peak_db, db)
            self._total_voiced_samples += samples
        self._silent_samples = 0 if voiced else self._silent_samples + samples
        self._steady(db, voiced, samples)
        if emit_speech:
            out.append(VADEvent("speech", bytes(self._buf), self._t))
        escaped = self.noise_escape_ms > 0 and self._steady_samples * 1000 >= self.noise_escape_ms * self.rate
        if escaped:
            # That steady sound is the room now: the next request has to rise
            # above it, and the noise alone opens nothing.
            self.noise_db = max(self.noise_db, self._steady_hi)
        if (
            self._silent_samples * 1000 >= self.hangover_ms * self.rate
            or escaped
            or len(self._buf) / 2 / self.rate >= self.max_utterance_s
        ):
            too_short = (
                self.min_speech_ms > 0
                and self._total_voiced_samples * 1000 < self.min_speech_ms * self.rate
            )
            if not too_short:
                out.append(VADEvent("end", bytes(self._buf), self._t))
            self._active = False
            self._voiced_samples = 0
            self._total_voiced_samples = 0
            self._peak_db = -120.0
            self._buf = bytearray()
            self._pre = []
            if self.neural_vad is not None:
                self.neural_vad.reset()
        return out

    def utterance(self) -> bytes:
        """The open utterance so far (pre-roll included), or b"" between utterances."""
        return bytes(self._buf) if self._active else b""

    def _steady(self, db: float, voiced: bool, samples: int) -> None:
        """Track the run of quiet, steady sound (see the module doc). Silence
        neither extends nor breaks it: the hangover handles silence."""
        if not voiced:
            return
        if db > self._peak_db - self.noise_escape_db:
            self._steady_samples = 0  # speech-loud: not noise
            return
        lo, hi = min(self._steady_lo, db), max(self._steady_hi, db)
        if self._steady_samples and hi - lo <= self.noise_steady_db:
            self._steady_lo, self._steady_hi = lo, hi
            self._steady_samples += samples
        else:  # the first quiet chunk, or the level moved: a new run starts here
            self._steady_lo = self._steady_hi = db
            self._steady_samples = samples

    def flush(self) -> list[VADEvent]:
        if self._active and self._buf:
            self._active = False
            pcm, self._buf = bytes(self._buf), bytearray()
            return [VADEvent("end", pcm, self._t)]
        return []
