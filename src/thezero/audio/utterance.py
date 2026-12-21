"""What a push-to-talk recording asks for, before anything is planned.

  heard_speech(pcm, rate)   False for silence: nothing is transcribed (or sent
                            to a cloud speech service) for a recording without
                            a single loud enough moment
  clean_transcript(text)    drops the non-speech tags speech-to-text writes for
                            noise ("[BLANK_AUDIO]", "(coughing)", "[gunshot]", "♪")
  is_stop(text)             True when the whole utterance is a stop word
                            ("stop", "arrête", "توقف" ...): the session stops
                            the running task instead of starting a new one

Stop words are whole utterances only, so "stop the timer" stays a task.
"""

from __future__ import annotations

import re
import unicodedata

from .vad import rms_dbfs

# Quieter than this in every 30 ms window: digital or near silence. Far below
# speech from any microphone (about -40 to -15 dBFS), so a quiet speaker
# still gets through; a noisy room does too and is left to the transcript check.
SILENCE_DBFS = -55.0
_WINDOW_S = 0.03


def heard_speech(pcm: bytes, rate: int) -> bool:
    step = max(2, int(rate * _WINDOW_S) * 2)
    return any(rms_dbfs(pcm[i : i + step]) > SILENCE_DBFS for i in range(0, len(pcm), step))


# [BLANK_AUDIO], [ Silence ], (coughs), (music), *laughs*, ♪ ... ♪
_TAGS = re.compile(r"\[[^\]]*\]|\([^)]*\)|\*[^*]*\*|[♪♫]+")


def clean_transcript(text: str) -> str:
    """The spoken words only; "" when the transcript holds nothing but noise tags."""
    words = _TAGS.sub(" ", text or "")
    if not any(unicodedata.category(ch)[0] in "LN" for ch in words):
        return ""
    return " ".join(words.split())


def _norm(text: str) -> str:
    """Lower case, no punctuation except ' and -, no combining marks (Arabic
    short vowels, decomposed accents), single spaces."""
    s = unicodedata.normalize("NFD", text.replace("’", "'").lower())
    s = "".join(
        " " if unicodedata.category(ch)[0] == "P" and ch not in "'-" else ch
        for ch in s
        if unicodedata.category(ch) != "Mn"
    )
    return " ".join(s.split()).strip(" '-")


_STOP_WORDS = {
    # English
    "stop",
    "stop it",
    "stop now",
    "stop that",
    "stop stop",
    "cancel",
    "cancel that",
    "cancel it",
    "abort",
    "halt",
    "never mind",
    "nevermind",
    "freeze",
    # French
    "arrête",
    "arrete",
    "arrêtez",
    "arretez",
    "arrête-toi",
    "arrête toi",
    "arrête ça",
    "stoppe",
    "annule",
    "annuler",
    # Spanish, Portuguese
    "para",
    "pare",
    "detente",
    "alto",
    "cancela",
    "basta",
    "parar",
    # German
    "stopp",
    "abbrechen",
    "aufhören",
    "hör auf",
    # Arabic (with and without the article and hamza forms)
    "توقف",
    "وقف",
    "قف",
    "أوقف",
    "اوقف",
    "كفى",
    "إلغاء",
    "الغاء",
    "ألغ",
    "الغ",
    # Hindi, Chinese, Japanese, Korean, Russian
    "रुको",
    "बंद करो",
    "रुक जाओ",
    "停",
    "停止",
    "停下",
    "别动",
    "取消",
    "止めて",
    "やめて",
    "ストップ",
    "止まれ",
    "멈춰",
    "그만",
    "정지",
    "стоп",
    "остановись",
    "хватит",
    "отмена",
}
_STOP_WORDS = {_norm(w) for w in _STOP_WORDS}
_POLITE = r"hey|ok|okay|please|thezero|s'il te plait|por favor|bitte|من فضلك"
_LEAD = re.compile(rf"^(?:(?:{_POLITE})\s+)+")
_TRAIL = re.compile(rf"(?:\s+(?:{_POLITE}))+$")


def is_stop(text: str) -> bool:
    s = _norm(clean_transcript(text))
    s = _TRAIL.sub("", _LEAD.sub("", s)).strip()
    if s in _STOP_WORDS:
        return True
    # "stop, stop" / "arrête arrête"
    parts = s.split()
    return len(parts) in (2, 3) and len(set(parts)) == 1 and parts[0] in _STOP_WORDS


# Common STT hallucinations on silence/noise/fans and stray ambient filler words.
_HALLUCINATION_PHRASES = frozenset(
    {
        "thanks for watching",
        "thank you for watching",
        "thanks for listening",
        "thank you for listening",
        "please subscribe",
        "like and subscribe",
        "subscribe",
        "see you next time",
        "see you in the next video",
        "subtitles by the amara org community",
        "amara org",
        "transcribed by",
        "subtitles by",
        "closed captioning",
        "copyright",
        "you",
        "me",
        "it",
        "a",
        "i",
        "the",
        "um",
        "uh",
        "erm",
        "er",
        "ah",
        "oh",
        "eh",
        "hm",
        "hmm",
        "hmmm",
        "mhm",
        "mm",
        "mmm",
        "uh huh",
        "oof",
        "shh",
        "whoa",
        "huh",
        "yeah",
        "yep",
        "yup",
        "nope",
        "yes",
        "no",
        "ok",
        "okay",
        "alright",
        "right",
        "sure",
        "cool",
        "nice",
        "fine",
        "good",
        "great",
        "thanks",
        "thank you",
        "sorry",
        "hello",
        "hi",
        "hey",
        "yo",
        "bye",
        "goodbye",
        "what",
        "music",
        "applause",
        "laughter",
        "sigh",
        "cough",
        "silence",
        "blank audio",
    }
)
_HALLUCINATION_SUBSTR = (
    "thanks for watching",
    "thank you for watching",
    "like and subscribe",
    "subtitles by ",
    "transcribed by ",
    "amara.org",
)
_FILLER_TOKENS = frozenset({"um", "uh", "erm", "er", "ah", "oh", "eh", "hm", "hmm", "mhm", "mm", "mmm", "shh"})


def is_hallucination_or_filler(text: str) -> bool:
    """True when a transcript is silence hallucination, noise tag, or lone filler/chatter."""
    cleaned = clean_transcript(text)
    if not cleaned:
        return True
    s = _norm(cleaned)
    if len(s) <= 1:
        return True
    if s in _HALLUCINATION_PHRASES:
        return True
    low = cleaned.lower()
    if any(sub in low for sub in _HALLUCINATION_SUBSTR):
        return True
    parts = s.split()
    # Repeated filler sounds like "uh um hmm" or "hmm hmm"
    if all(p in _FILLER_TOKENS for p in parts):
        return True
    return False
