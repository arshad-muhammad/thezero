"""Lightweight Windows WinRT OCR (`Windows.Media.Ocr`) with persistent worker & fallback."""

from __future__ import annotations

import atexit
import json
import os
import re
import subprocess
import sys
import tempfile
import threading
import time
from dataclasses import dataclass, field
from io import BytesIO
from pathlib import Path
from typing import Any, Callable

from PIL import Image

from ..types import Frame

_ORDINALS = {
    "first": 1,
    "1st": 1,
    "second": 2,
    "2nd": 2,
    "third": 3,
    "3rd": 3,
    "fourth": 4,
    "4th": 4,
    "fifth": 5,
    "5th": 5,
    "sixth": 6,
    "last": -1,
}

_STOP_WORDS = frozenset(
    {
        "the",
        "a",
        "an",
        "on",
        "in",
        "of",
        "to",
        "at",
        "for",
        "item",
        "button",
        "link",
        "profile",
        "card",
        "click",
        "open",
        "select",
        "pick",
        "choose",
        "option",
        "result",
        "tab",
        "row",
        "one",
    }
)

_PS_WORKER_SCRIPT = r"""
Add-Type -AssemblyName System.Runtime.WindowsRuntime
$asTask = ([System.WindowsRuntimeSystemExtensions].GetMethods() | Where-Object {
    $_.Name -eq 'AsTask' -and $_.GetParameters().Count -eq 1 -and $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncOperation`1'
})[0]
$asTaskAction = ([System.WindowsRuntimeSystemExtensions].GetMethods() | Where-Object {
    $_.Name -eq 'AsTask' -and $_.GetParameters().Count -eq 1 -and $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncAction'
})[0]
function Await($op, $t) {
    $asTask.MakeGenericMethod($t).Invoke($null, @($op)).GetAwaiter().GetResult()
}
[Windows.Storage.Streams.InMemoryRandomAccessStream, Windows.Storage.Streams, ContentType=WindowsRuntime] | Out-Null
[Windows.Storage.Streams.DataWriter, Windows.Storage.Streams, ContentType=WindowsRuntime] | Out-Null
[Windows.Graphics.Imaging.BitmapDecoder, Windows.Graphics.Imaging, ContentType=WindowsRuntime] | Out-Null
[Windows.Media.Ocr.OcrEngine, Windows.Foundation, ContentType=WindowsRuntime] | Out-Null
$eng = [Windows.Media.Ocr.OcrEngine]::TryCreateFromUserProfileLanguages()
while (($path = [Console]::In.ReadLine()) -ne $null) {
    $path = $path.Trim()
    if (-not $path) { continue }
    if ($path -eq '__QUIT__') { break }
    try {
        if (-not $eng) {
            [Console]::Out.WriteLine('{"text":"","lines":[]}')
            [Console]::Out.Flush()
            continue
        }
        $bytes = [System.IO.File]::ReadAllBytes($path)
        $stream = New-Object Windows.Storage.Streams.InMemoryRandomAccessStream
        $writer = New-Object Windows.Storage.Streams.DataWriter($stream)
        try {
            $writer.WriteBytes($bytes)
            $null = Await ($writer.StoreAsync()) ([uint32])
            $null = $writer.DetachStream()
            $stream.Seek(0)
            $dec = Await ([Windows.Graphics.Imaging.BitmapDecoder]::CreateAsync($stream)) ([Windows.Graphics.Imaging.BitmapDecoder])
            $bmp = Await ($dec.GetSoftwareBitmapAsync()) ([Windows.Graphics.Imaging.SoftwareBitmap])
            $res = Await ($eng.RecognizeAsync($bmp)) ([Windows.Media.Ocr.OcrResult])
            $linesOut = New-Object System.Collections.ArrayList
            foreach ($ln in $res.Lines) {
                $wordsOut = New-Object System.Collections.ArrayList
                $minX = 1e9; $minY = 1e9; $maxX = -1e9; $maxY = -1e9
                foreach ($w in $ln.Words) {
                    $r = $w.BoundingRect
                    if ($r.X -lt $minX) { $minX = $r.X }
                    if ($r.Y -lt $minY) { $minY = $r.Y }
                    if (($r.X + $r.Width) -gt $maxX) { $maxX = $r.X + $r.Width }
                    if (($r.Y + $r.Height) -gt $maxY) { $maxY = $r.Y + $r.Height }
                    [void]$wordsOut.Add(@{
                        text = [string]$w.Text
                        x = [math]::Round($r.X, 1)
                        y = [math]::Round($r.Y, 1)
                        w = [math]::Round($r.Width, 1)
                        h = [math]::Round($r.Height, 1)
                    })
                }
                if ($wordsOut.Count -gt 0) {
                    [void]$linesOut.Add(@{
                        text = [string]$ln.Text
                        x = [math]::Round($minX, 1)
                        y = [math]::Round($minY, 1)
                        w = [math]::Round([math]::Max(1, $maxX - $minX), 1)
                        h = [math]::Round([math]::Max(1, $maxY - $minY), 1)
                        words = $wordsOut
                    })
                }
            }
            $obj = @{ text = [string]$res.Text; lines = $linesOut }
            [Console]::Out.WriteLine(($obj | ConvertTo-Json -Depth 6 -Compress))
        } finally {
            $writer.Dispose()
            $stream.Dispose()
        }
    } catch {
        $err = [string]$_.Exception.Message
        $obj = @{ text = ""; lines = @(); error = $err }
        [Console]::Out.WriteLine(($obj | ConvertTo-Json -Depth 3 -Compress))
    }
    [Console]::Out.Flush()
}
"""


@dataclass(frozen=True)
class OcrWord:
    text: str
    x: float
    y: float
    w: float
    h: float


@dataclass(frozen=True)
class OcrLine:
    text: str
    x: float
    y: float
    w: float
    h: float
    words: tuple[OcrWord, ...] = ()

    @property
    def center(self) -> tuple[int, int]:
        return int(round(self.x + self.w / 2.0)), int(round(self.y + self.h / 2.0))


@dataclass
class OcrResult:
    text: str = ""
    lines: list[OcrLine] = field(default_factory=list)
    latency_ms: float = 0.0
    error: str = ""

    def chips(self, gap_factor: float = 1.8) -> list[OcrLine]:
        """Split wide horizontal OCR lines into separate spatial chips when large gaps exist."""
        out: list[OcrLine] = []
        for ln in self.lines:
            if len(ln.words) <= 1:
                out.append(ln)
                continue
            groups: list[list[OcrWord]] = [[ln.words[0]]]
            for w in ln.words[1:]:
                prev = groups[-1][-1]
                gap = w.x - (prev.x + prev.w)
                if gap > max(12.0, max(prev.h, ln.h) * gap_factor):
                    groups.append([w])
                else:
                    groups[-1].append(w)
            for grp in groups:
                x0 = min(w.x for w in grp)
                y0 = min(w.y for w in grp)
                x1 = max(w.x + w.w for w in grp)
                y1 = max(w.y + w.h for w in grp)
                out.append(
                    OcrLine(
                        text=" ".join(w.text for w in grp),
                        x=round(x0, 1),
                        y=round(y0, 1),
                        w=round(max(1.0, x1 - x0), 1),
                        h=round(max(1.0, y1 - y0), 1),
                        words=tuple(grp),
                    )
                )
        return out

    def as_elements(self) -> list[dict[str, Any]]:
        return [
            {
                "role": "AXStaticText",
                "title": ln.text,
                "x": ln.x,
                "y": ln.y,
                "w": ln.w,
                "h": ln.h,
                "source": "ocr",
            }
            for ln in self.chips()
            if ln.text.strip() and ln.w > 0 and ln.h > 0
        ]


class _PersistentWinOcrWorker:
    """Keeps one PowerShell WinRT OcrEngine process warm across frames (~30-80ms per OCR vs ~600ms cold)."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._proc: subprocess.Popen[str] | None = None

    def _ensure(self) -> subprocess.Popen[str]:
        if self._proc is not None and self._proc.poll() is None:
            return self._proc
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        self._proc = subprocess.Popen(
            ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", _PS_WORKER_SCRIPT],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
            creationflags=flags,
        )
        return self._proc

    def recognize_path(self, img_path: str, timeout_s: float = 6.0) -> dict[str, Any]:
        with self._lock:
            proc = self._ensure()
            assert proc.stdin is not None and proc.stdout is not None
            try:
                proc.stdin.write(img_path + "\n")
                proc.stdin.flush()
            except Exception:
                self.close()
                proc = self._ensure()
                assert proc.stdin is not None and proc.stdout is not None
                proc.stdin.write(img_path + "\n")
                proc.stdin.flush()

            holder: list[str] = []

            def _read() -> None:
                try:
                    holder.append(proc.stdout.readline())  # type: ignore[union-attr]
                except Exception:
                    holder.append("")

            t = threading.Thread(target=_read, daemon=True)
            t.start()
            t.join(timeout=timeout_s)
            if not holder or not holder[0].strip():
                self.close()
                return {"text": "", "lines": [], "error": "ocr_timeout"}
            try:
                return json.loads(holder[0].strip())
            except Exception as exc:
                return {"text": "", "lines": [], "error": f"ocr_parse:{exc}"}

    def close(self) -> None:
        p, self._proc = self._proc, None
        if p is None:
            return
        try:
            if p.stdin:
                p.stdin.write("__QUIT__\n")
                p.stdin.flush()
        except Exception:
            pass
        try:
            p.terminate()
        except Exception:
            pass


_WORKER = _PersistentWinOcrWorker()
atexit.register(_WORKER.close)


def run_ocr(
    frame: Frame,
    *,
    bbox: tuple[int, int, int, int] | None = None,
    recognize_file_fn: Callable[[str], dict[str, Any]] | None = None,
) -> OcrResult:
    """Run local Windows WinRT OCR on `frame` (or cropped `bbox = (x, y, w, h)`), mapping coords back to frame."""
    t0 = time.perf_counter()
    if recognize_file_fn is None and sys.platform != "win32":
        return OcrResult(latency_ms=0.0, error="unsupported_platform")
    try:
        with Image.open(BytesIO(frame.jpeg)) as im:
            ox, oy = 0, 0
            crop = im
            if bbox is not None:
                bx, by, bw, bh = bbox
                left = max(0, min(im.width - 1, int(bx)))
                top = max(0, min(im.height - 1, int(by)))
                right = max(left + 1, min(im.width, int(bx + bw)))
                bottom = max(top + 1, min(im.height, int(by + bh)))
                crop = im.crop((left, top, right, bottom))
                ox, oy = left, top

            # Small crops benefit slightly from 2x upscale so WinRT OCR reads crisp small UI labels cleanly.
            scale = 1.0
            if min(crop.width, crop.height) < 180 and max(crop.width, crop.height) < 900:
                scale = 2.0
                crop = crop.resize((crop.width * 2, crop.height * 2), Image.Resampling.BILINEAR)

            fd, tmp_path = tempfile.mkstemp(prefix="thezero_ocr_", suffix=".png")
            os.close(fd)
            try:
                crop.convert("RGB").save(tmp_path, "PNG")
                fn = recognize_file_fn or _WORKER.recognize_path
                raw = fn(tmp_path)
            finally:
                try:
                    os.unlink(tmp_path)
                except OSError:
                    pass
    except Exception as exc:
        return OcrResult(latency_ms=round((time.perf_counter() - t0) * 1000.0, 2), error=str(exc))

    inv = 1.0 / scale
    lines_out: list[OcrLine] = []
    for ln in raw.get("lines") or []:
        words_out = tuple(
            OcrWord(
                text=str(w.get("text") or ""),
                x=round(ox + float(w.get("x", 0.0)) * inv, 1),
                y=round(oy + float(w.get("y", 0.0)) * inv, 1),
                w=round(float(w.get("w", 0.0)) * inv, 1),
                h=round(float(w.get("h", 0.0)) * inv, 1),
            )
            for w in (ln.get("words") or [])
            if str(w.get("text") or "").strip()
        )
        txt = str(ln.get("text") or "").strip()
        if not txt:
            continue
        lines_out.append(
            OcrLine(
                text=txt,
                x=round(ox + float(ln.get("x", 0.0)) * inv, 1),
                y=round(oy + float(ln.get("y", 0.0)) * inv, 1),
                w=round(float(ln.get("w", 0.0)) * inv, 1),
                h=round(float(ln.get("h", 0.0)) * inv, 1),
                words=words_out,
            )
        )
    latency_ms = round((time.perf_counter() - t0) * 1000.0, 2)
    return OcrResult(
        text=str(raw.get("text") or "\n".join(l.text for l in lines_out)),
        lines=lines_out,
        latency_ms=latency_ms,
        error=str(raw.get("error") or ""),
    )


def _norm_words(text: str) -> list[str]:
    return [w for w in re.findall(r"[a-z0-9]+", (text or "").lower()) if w]


def match_ocr_target(query: str, ocr: OcrResult, *, threshold: float = 0.45) -> dict[str, Any] | None:
    """Match a natural-language target (`'Downloads'`, `'third profile'`, `'Sign in'`) against OCR lines."""
    toks = _norm_words(query)
    chunks = ocr.chips() if ocr.lines else []
    if not toks or not chunks:
        return None
    ordinal = next((_ORDINALS[t] for t in toks if t in _ORDINALS), None)
    content = [t for t in toks if t not in _ORDINALS and t not in _STOP_WORDS]
    if not content and ordinal is None:
        content = [t for t in toks if t not in _ORDINALS]
    if not content and ordinal is None:
        return None

    if not content and ordinal is not None:
        ordered = sorted(chunks, key=lambda ln: (round(ln.y / 24.0), ln.x))
        idx = len(ordered) - 1 if ordinal == -1 else ordinal - 1
        if 0 <= idx < len(ordered):
            win = ordered[idx]
            cx, cy = win.center
            return {
                "x": cx,
                "y": cy,
                "w": win.w,
                "h": win.h,
                "label": win.text,
                "score": 0.65,
                "via": "ocr",
            }
        return None

    scored: list[tuple[float, OcrLine]] = []
    for ln in chunks:
        lw = set(_norm_words(ln.text))
        if not lw:
            continue
        hits = sum(1 for t in content if t in lw or any(x.startswith(t) or t.startswith(x) for x in lw if len(x) > 2))
        if hits <= 0:
            continue
        score = hits / len(content)
        if " ".join(content) in ln.text.lower():
            score = min(1.0, score + 0.25)
        scored.append((score, ln))
    if not scored:
        return None
    best = max(s for s, _ in scored)
    if best < threshold:
        return None

    if ordinal is None:
        s, win = max(scored, key=lambda pair: (pair[0], -pair[1].y))
    else:
        group = sorted(
            (pair[1] for pair in scored if pair[0] >= best - 0.2),
            key=lambda ln: (round(ln.y / 24.0), ln.x),
        )
        idx = len(group) - 1 if ordinal == -1 else ordinal - 1
        if idx < 0 or idx >= len(group):
            return None
        win = group[idx]
        s = best

    cx, cy = win.center
    return {
        "x": cx,
        "y": cy,
        "w": win.w,
        "h": win.h,
        "label": win.text,
        "score": round(s, 3),
        "via": "ocr",
    }
