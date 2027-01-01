"""Speech-to-text on this computer: Telegram's TinyASR models (INT4 ONNX
exports from istupakov/tinyasr-onnx), run by ONNX Runtime on the CPU through
onnx-asr.

Specs: `tinyasr:en-es-it-pt`, `tinyasr:en-ru-uk`, `tinyasr:fr-de`.
A model is fetched once with `thezero speech-model install <spec>`, pinned to
one revision and checked against the hashes below. After that nothing leaves
the machine to transcribe.

Needs the `local-stt` extra (onnx-asr, onnxruntime, numpy). TheZero.dmg's
brain ships with it (hashed in scripts/brain-lock.txt) and install.sh adds it
on Python 3.12 or 3.13. Nothing installs Python packages at runtime: only
the model files are downloaded, each checked against its SHA-256.
"""

from __future__ import annotations

import asyncio
import hashlib
import importlib.metadata
import os
import shutil
import sys
import tempfile
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Iterable

import httpx

RATE = 16_000
THREADS = 4  # more can be slower on CPU for small transducer models
CHUNK = 1 << 20


UNSUPPORTED = (
    "On-device speech needs Python 3.12 or 3.13; TheZero runs on "
    f"{sys.version_info[0]}.{sys.version_info[1]} here. Install Python 3.13, delete the .venv folder in the TheZero folder, then run: make app"
)


NO_RUNTIME = (
    "On-device speech is not part of this brain (the local-stt extra). TheZero.dmg includes it; "
    "for a source install with Python 3.12 or 3.13, run in the TheZero folder: make app"
)


class LocalSpeechError(RuntimeError):
    """The local model cannot run. The message is for the user."""


@dataclass(frozen=True)
class LocalModel:
    folder: str
    repo: str
    revision: str
    files: dict[str, tuple[str, int, str]]  # saved name: (name in the repo, bytes, sha256)
    kind: str  # onnx-asr's model type
    variant: str  # the file name suffix onnx-asr looks for
    languages: tuple[str, ...] = ()  # must be told the language, one of these; () detects it


MODELS = {
    "tinyasr:en-es-it-pt": LocalModel(
        "tinyasr-en-es-it-pt-int4",
        "istupakov/tinyasr-onnx",
        "0581053930cfdbe9fa4b5ba105046b0f258f5e70",
        {
            "config.json": (
                "en-es-it-pt/config.json",
                421,
                "b6f0df0a575a2064a5621bf98f2fc5ea5ce77800d4cc2f16d3e1a3ae709c14f6",
            ),
            "tokens.json": (
                "en-es-it-pt/tokens.json",
                44997,
                "cc4e4f55f92782678576ee99898a2fe25e55600481f00598aa5e147254223d37",
            ),
            "decoder.int4.onnx": (
                "en-es-it-pt/decoder.int4.onnx",
                2400814,
                "f774b87357e47877a2e50aa7138149f5cdd176782087a0927b10535b4cbf5868",
            ),
            "joiner.int4.onnx": (
                "en-es-it-pt/joiner.int4.onnx",
                2152402,
                "fe8ee2bb7cc35ed28dadae3dfa564c506fde9a0e5013fdd9d776a8b74150e77d",
            ),
            "encoder.int4.onnx": (
                "en-es-it-pt/encoder.int4.onnx",
                42429261,
                "306a99fd341adf0e5283cb39a1f0707f080669905a4ce8b33002990ceb5e3888",
            ),
        },
        "tinyasr",
        "int4",
        ("en", "es", "it", "pt"),
    ),
    "tinyasr:en-ru-uk": LocalModel(
        "tinyasr-en-ru-uk-int4",
        "istupakov/tinyasr-onnx",
        "0581053930cfdbe9fa4b5ba105046b0f258f5e70",
        {
            "config.json": (
                "en-ru-uk/config.json",
                438,
                "b0867daa581ff96ac12a2130d8e2fdeafc68be89049ddc286ecb5450f0289fae",
            ),
            "tokens.json": (
                "en-ru-uk/tokens.json",
                38868,
                "008f37348ae8075df2ba0ad6a0772d5a924dfe54da2c23948d9e34cc4032093d",
            ),
            "decoder.int4.onnx": (
                "en-ru-uk/decoder.int4.onnx",
                4278911,
                "daca3c56f4c2d6807368d39b694fe90f44b900836d1a097e91ceb5db7c8f0506",
            ),
            "joiner.int4.onnx": (
                "en-ru-uk/joiner.int4.onnx",
                1622473,
                "8553e6e724ae635bb8ef9360fbea320c79b69f75fbadb8f9830cf3edb9155ca8",
            ),
            "encoder.int4.onnx": (
                "en-ru-uk/encoder.int4.onnx",
                42429261,
                "f10b86af39b38070e6c96c3a6892816d9e311d93785cd519970904d4c38f01f7",
            ),
        },
        "tinyasr",
        "int4",
        ("en", "ru", "uk"),
    ),
    "tinyasr:fr-de": LocalModel(
        "tinyasr-fr-de-int4",
        "istupakov/tinyasr-onnx",
        "0581053930cfdbe9fa4b5ba105046b0f258f5e70",
        {
            "config.json": (
                "fr-de/config.json",
                398,
                "52c2156ea193dd62c33e4e9204565fb46fe43444cc99a882ee9b156c2820dbbd",
            ),
            "tokens.json": (
                "fr-de/tokens.json",
                22688,
                "9a5f5da9d45c8379c7256940be33547310a60463857e37a880441e780b7a6669",
            ),
            "decoder.int4.onnx": (
                "fr-de/decoder.int4.onnx",
                3754624,
                "4314a10251836a69df759c1fc965037adcf38b9abd6656bc2f873e674af8d19d",
            ),
            "joiner.int4.onnx": (
                "fr-de/joiner.int4.onnx",
                1088969,
                "2f3085f456aaa720a5dee637f4da9e0de6e74d30975a87304d7e483dc96f52f8",
            ),
            "encoder.int4.onnx": (
                "fr-de/encoder.int4.onnx",
                42429261,
                "f8afcb25e6be72dbd0776288e3127f7e75ce00ef15e6dc5414c16657de0aa39d",
            ),
        },
        "tinyasr",
        "int4",
        ("fr", "de"),
    ),
}
DEFAULT = "tinyasr:en-es-it-pt"


def is_local(spec: str) -> bool:
    return spec in MODELS


def models_root() -> Path:
    root = os.environ.get("THEZERO_MODELS_DIR")
    if root:
        return Path(root).expanduser()
    if sys.platform == "darwin":
        return Path.home() / "Library/Application Support/TheZero/models"
    return Path.home() / ".thezero/models"


def model_dir(spec: str) -> Path:
    return models_root() / MODELS[spec].folder


def other_copies() -> list[Path]:
    """Model folders of another app that may hold the same files (Handy)."""
    return [Path.home() / "Library/Application Support/com.pais.handy/models"] if sys.platform == "darwin" else []


def python_supported() -> bool:
    """The versions the extra's pins have wheels for (pyproject.toml)."""
    return (3, 12) <= sys.version_info[:2] < (3, 14)


def runtime_available() -> bool:
    """Whether the `local-stt` extra is installed. pip and uv write INSTALLER
    after a package's files, so an interrupted install does not count."""
    try:
        return all(
            importlib.metadata.distribution(d).read_text("INSTALLER") for d in ("onnx-asr", "onnxruntime", "numpy")
        )
    except importlib.metadata.PackageNotFoundError:
        return False


def problem(spec: str) -> str | None:
    """Why this model cannot run now and what to do about it, or None."""
    fix = f"Download it in Settings > Voice, or run: thezero speech-model install {spec}"
    if not python_supported():
        return UNSUPPORTED
    if not runtime_available():
        return NO_RUNTIME
    if not installed(spec):
        return f"The speech model {spec} is not downloaded. {fix}"
    return None


def installed(spec: str) -> bool:
    """Sizes only: the hashes were checked when the files were written."""
    folder = model_dir(spec)
    return all(
        (folder / n).is_file() and (folder / n).stat().st_size == size for n, (_, size, _) in MODELS[spec].files.items()
    )


def install(
    spec: str,
    progress: Callable[[float], None] = lambda _: None,
    *,
    copies: Iterable[Path] | None = None,
    http: httpx.Client | None = None,
) -> Path:
    """Copy or download the model. A file appears under its name only after
    its hash matched, so a stopped download never looks installed."""
    model = MODELS[spec]
    folder = model_dir(spec)
    try:
        folder.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise LocalSpeechError(f"Cannot create the speech model folder: {exc.strerror or exc}") from exc
    total = sum(size for _, size, _ in model.files.values())
    done = 0
    client = http or httpx.Client(follow_redirects=True, timeout=httpx.Timeout(30.0))
    try:
        for name, (remote, size, sha) in model.files.items():
            target = folder / name

            # The helper runs within this iteration with these file values.
            def save(chunks: Iterable[bytes], target=target, size=size, sha=sha, done=done) -> bool:
                digest, got = hashlib.sha256(), 0
                fd, temp_path = tempfile.mkstemp(prefix=f"{target.name}.", suffix=".part", dir=folder)
                part = Path(temp_path)
                try:
                    with os.fdopen(fd, "wb") as f:
                        for chunk in chunks:
                            got += len(chunk)
                            if got > size:
                                return False
                            f.write(chunk)
                            digest.update(chunk)
                            progress(min(1.0, (done + got) / total))
                    if digest.hexdigest() != sha:
                        return False
                    part.replace(target)
                    return True
                finally:
                    part.unlink(missing_ok=True)

            def read(path: Path) -> Iterable[bytes]:
                with path.open("rb") as f:
                    while chunk := f.read(CHUNK):
                        yield chunk

            sources = [target, *(d / model.folder / remote for d in (other_copies() if copies is None else copies))]
            try:
                ok = any(p.is_file() and p.stat().st_size == size and save(read(p)) for p in sources)
                if not ok:
                    with client.stream(
                        "GET", f"https://huggingface.co/{model.repo}/resolve/{model.revision}/{remote}"
                    ) as resp:
                        resp.raise_for_status()
                        ok = save(resp.iter_bytes(CHUNK))
            except httpx.HTTPStatusError as exc:
                raise LocalSpeechError(
                    f"Download failed (HTTP {exc.response.status_code} for {name}). The pinned model revision may have changed."
                ) from exc
            except httpx.HTTPError as exc:
                raise LocalSpeechError(
                    f"Download failed ({type(exc).__name__}). Check your connection and try again."
                ) from exc
            if not ok:
                raise LocalSpeechError(f"The downloaded file {name} is not the expected one. Try again.")
            done += size
    except OSError as exc:
        raise LocalSpeechError(f"Cannot save the speech model: {exc.strerror or exc}") from exc
    finally:
        if http is None:
            client.close()
    return folder


def remove(spec: str) -> None:
    folder = model_dir(spec)
    try:
        shutil.rmtree(folder)
    except OSError as exc:
        if isinstance(exc, FileNotFoundError) and not folder.exists():
            return
        raise LocalSpeechError(f"Cannot remove the speech model: {exc.strerror or exc}") from exc


def language(supported: tuple[str, ...]) -> str:
    """The user's first preferred language the model knows, else its first."""
    wanted = [os.environ.get("THEZERO_SPEECH_LANGUAGE", "")]
    if sys.platform == "darwin":
        try:
            from Foundation import NSLocale

            wanted += list(NSLocale.preferredLanguages())
        except ImportError:
            pass
    wanted.append(os.environ.get("LANG", ""))
    for tag in wanted:
        code = tag.replace("_", "-").split("-")[0].lower()
        if code in supported:
            return code
    return supported[0]


class Model:
    def __init__(self, spec: str):
        import numpy as np
        import onnx_asr
        import onnxruntime as ort

        m = MODELS[spec]
        opts = ort.SessionOptions()
        opts.intra_op_num_threads = min(THREADS, os.cpu_count() or 1)
        opts.log_severity_level = 3
        self.np, self.spec = np, spec
        self.options = {"language": language(m.languages)} if m.languages else {}
        self.asr = onnx_asr.load_model(
            m.kind, str(model_dir(spec)), quantization=m.variant, sess_options=opts, providers=["CPUExecutionProvider"]
        )

    def transcribe(self, pcm: bytes, rate: int, language_hint: str = "") -> str:
        np = self.np
        wave = np.frombuffer(pcm[: len(pcm) // 2 * 2], np.int16).astype(np.float32) / 32768
        if rate != RATE and len(wave):
            at = np.arange(int(len(wave) * RATE / rate)) * rate / RATE
            wave = np.interp(at, np.arange(len(wave)), wave).astype(np.float32)
        if len(wave) < RATE // 10:
            return ""
        # The loaded model is shared. Override its default only for this utterance.
        options = {"language": language_hint} if language_hint in MODELS[self.spec].languages else self.options
        return str(self.asr.recognize(wave, sample_rate=RATE, **options)).strip()


_model: Model | None = None
_lock = threading.Lock()  # one load, and one utterance at a time


def _run(spec: str, pcm: bytes | None, rate: int = RATE, language_hint: str = "") -> str:
    global _model
    with _lock:
        if _model is None or _model.spec != spec:
            if why := problem(spec):
                raise LocalSpeechError(why)
            _model = None  # free the other one first
            _model = Model(spec)
        return _model.transcribe(pcm, rate, language_hint) if pcm is not None else ""


def preload(spec: str) -> None:
    """Load the model in the background, so the first request does not wait."""
    if problem(spec) is None:
        threading.Thread(target=_run, args=(spec, None), name="speech-model", daemon=True).start()


class LocalTranscription:
    def __init__(self, spec: str, language_hint: str = ""):
        self.name = spec
        self.language_hint = language_hint
        self.last_ms = 0.0

    async def warm(self) -> None:
        """Load the model now (seconds), so the first request does not wait."""
        await asyncio.to_thread(_run, self.name, None)

    async def transcribe(self, pcm: bytes, rate: int) -> str:
        t0 = time.perf_counter()
        text = await asyncio.to_thread(_run, self.name, pcm, rate, self.language_hint)
        self.last_ms = (time.perf_counter() - t0) * 1000
        return text
