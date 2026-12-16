"""Audio: sources (WAV, mic), energy VAD, pluggable STT, voice pipeline."""

from .continuous import ContinuousVoiceController, ConversationVAD, GlobalHotkeyMonitor, resilient_mic_chunks
from .hybrid_stt import HybridSTT, TranscriptStabilizer, discover_local_stt
from .intent import ConversationMemory, VoiceIntent, classify_utterance, strip_wake_word
from .sources import mic_chunks, read_wav, wav_chunks, write_wav
from .stt import FakeSTT, make_stt
from .tts import InterruptibleSpeaker
from .vad import EnergyVAD, rms_dbfs
from .voice import VoiceEvent, VoicePipeline

__all__ = [
    "ContinuousVoiceController",
    "ConversationMemory",
    "ConversationVAD",
    "EnergyVAD",
    "FakeSTT",
    "GlobalHotkeyMonitor",
    "HybridSTT",
    "InterruptibleSpeaker",
    "TranscriptStabilizer",
    "VoiceEvent",
    "VoiceIntent",
    "VoicePipeline",
    "classify_utterance",
    "discover_local_stt",
    "make_stt",
    "mic_chunks",
    "read_wav",
    "resilient_mic_chunks",
    "rms_dbfs",
    "strip_wake_word",
    "wav_chunks",
    "write_wav",
]
