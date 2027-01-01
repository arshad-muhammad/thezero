"""Use the configured language for each utterance, including on a warm model."""

import asyncio
import sys
from unittest.mock import MagicMock

import pytest

from thezero.audio import local_speech
from thezero.audio.stt import make_stt
from thezero.config import Config

TINYASR = "tinyasr:en-es-it-pt"
PCM = bytes(6400)


@pytest.fixture
def runtime(monkeypatch):
    # A long enough wave for the recognizer, without the optional ONNX dependencies.
    numpy = MagicMock()
    wave = numpy.frombuffer.return_value.astype.return_value.__truediv__.return_value
    wave.__len__.return_value = len(PCM) // 2
    asr = MagicMock()
    asr.load_model.return_value.recognize.return_value = "test"
    monkeypatch.setitem(sys.modules, "numpy", numpy)
    monkeypatch.setitem(sys.modules, "onnx_asr", asr)
    monkeypatch.setitem(sys.modules, "onnxruntime", MagicMock())
    monkeypatch.setattr(local_speech, "_model", None)
    monkeypatch.setattr(local_speech, "problem", lambda _: None)
    monkeypatch.setenv("THEZERO_SPEECH_LANGUAGE", "en")
    return asr


def recognize(spec, code):
    stt = make_stt(spec, Config(stt_language=code))
    return asyncio.run(stt.transcribe(PCM, local_speech.RATE))


@pytest.mark.parametrize(
    "code,expected", [("it-IT", "it"), ("ES", "es"), ("pt_BR", "pt"), ("auto", "en"), ("ja", "en")]
)
def test_tinyasr_uses_supported_language_or_system_default(runtime, code, expected):
    assert recognize(TINYASR, code) == "test"
    assert runtime.load_model.return_value.recognize.call_args.kwargs["language"] == expected


def test_preloaded_model_does_not_keep_another_requests_language(runtime):
    local_speech._run(TINYASR, None)
    for code in ("es", "it", "", "pt"):
        recognize(TINYASR, code)
    assert runtime.load_model.call_count == 1
    calls = runtime.load_model.return_value.recognize.call_args_list
    assert [call.kwargs["language"] for call in calls] == ["es", "it", "en", "pt"]


@pytest.mark.parametrize(
    "spec,expected", [("tinyasr:en-es-it-pt", "en"), ("tinyasr:en-ru-uk", "en"), ("tinyasr:fr-de", "fr")]
)
def test_every_tinyasr_pack_passes_a_supported_language(runtime, spec, expected):
    recognize(spec, "ja")
    assert runtime.load_model.return_value.recognize.call_args.kwargs["language"] == expected
