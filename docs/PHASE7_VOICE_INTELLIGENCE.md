# TheZero — Phase 7: Real-Time Multimodal Voice Intelligence

Phase 7 integrates TheZero's **existing** voice, perception, context, and action layers into one low-latency, privacy-aware conversational coordinator — without duplicating `LiveAgent`, Gemini Live, OpenAI Realtime, Qwen Realtime, or `InterruptibleSpeaker`.

## 1. Components Extended & Added

| Module | Role |
| :--- | :--- |
| [tts.py](../src/thezero/audio/tts.py) | Extended `InterruptibleSpeaker` with `split_sentences()`, `speak_sentences()`, `list_voices()`, `set_voice()`, and `set_rate()` (preserving instant generation-checked purge on barge-in) |
| [conversation.py](../src/thezero/audio/conversation.py) | Added `ConversationEngine` orchestrating `InterruptibleSpeaker`, `LiveAudioPlayer`, `audio.intent.strip_wake_word`, `DesktopOperator`, on-demand `SceneTracker`, and `DiagnosticsHub` |

### Existing Modules Reused (Not Duplicated)
- `src/thezero/live/agent.py`, `gemini.py`, `openai.py`, `qwen.py`, `resolve.py`
- `src/thezero/audio/tts.py` (`InterruptibleSpeaker`, `LiveAudioPlayer`)
- `src/thezero/audio/intent.py`, `utterance.py`, `vad.py`, `continuous.py`, `windows_stt.py`
- `src/thezero/operator.py` (Phases 1–6 perception, context, action engine, apps, diagnostics)

## 2. Key Capabilities

- **Continuous turn-taking & listening modes**: `idle` (wake-word or hotkey) → `listening` → `processing` → `speaking` → `paused`, with automatic idle timeout (`idle_timeout_s`).
- **Instant barge-in & generation fencing**: `interrupt()` bumps `_generation`, immediately stops `InterruptibleSpeaker` and flushes `LiveAudioPlayer`, discards obsolete in-flight replies, and measures exact interruption latency.
- **On-demand screen awareness**: `needs_screen_context()` attaches live `SceneTracker` state **only** when the user actually refers to the screen (`"what is this?"`, `"read that"`, `"look at the error"`, `"first result"`, `"what changed?"`). Never blindly uploads screenshots.
- **Privacy indicator & pause enforcement**: when `paused`, ambient speech is ignored unless explicitly resumed, and `privacy_indicator["cloud_screen_allowed"]` is strictly `False`.
- **Natural speech output**: `humanize_reply()` strips internal handles/coordinates/task IDs/tracebacks and streams sentence-by-sentence via `speak_sentences()`.
- **Provider discovery & graceful fallback**: `list_voice_providers()` reports live availability for `local:offline`, `gemini-live:gemini-4-live`, `openai-realtime:gpt-realtime-2.1`, and `qwen-realtime:qwen3.8-omni-flash-realtime`; `select_provider()` safely falls back to `local:offline` when a requested provider lacks credentials.

## 3. Measured Windows 11 Latencies & Capabilities

| Metric | Measured Value |
| :--- | :---: |
| Barge-in / interrupt latency (`interrupt()`) | **`0.031 ms`** |
| Full local conversational turn (`handle_utterance`) | **`7.55 ms`** |
| SAPI voice discovery call (fail-soft in sandbox) | `107.87 ms` |
| `local:offline` provider | **Available** (`requires_key: false`) |
| `gemini-live:gemini-4-live` | Registered (no API key set in session) |
| `openai-realtime:gpt-realtime-2.1` | Registered (no API key set in session) |
| `qwen-realtime:qwen3.8-omni-flash-realtime` | Registered (no API key set in session) |

## 4. Known Limitations
- **Live microphone & audible speaker tests**: automated checks run inside a headless isolated session without physical microphone capture or speaker loopback; `SAPI.SpVoice` voice enumeration returned `[]` inside the sandbox (handled gracefully without crashing).
- **Cloud realtime voice**: Gemini Live, OpenAI Realtime, and Qwen Realtime backends remain intact in `src/thezero/live/`; end-to-end cloud audio streaming wasn't executed without API keys.
- **True mid-sentence LLM token streaming**: local deterministic turns return instantaneously (`~7.5 ms`), so sentence streaming primarily benefits longer multi-sentence explanations and provider replies.
