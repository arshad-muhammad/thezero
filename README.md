<p align="center">
  <img src="assets/logos/logo-text.png" alt="TheZero" width="320">
</p>

<p align="center">
  <a href="LICENSE"><img src="https://img.shields.io/badge/license-MIT-blue" alt="License: MIT"></a>
  <img src="https://img.shields.io/badge/python-3.11%2B-blue" alt="Python 3.11+">
  <img src="https://img.shields.io/badge/platform-Windows%20%7C%20macOS-black" alt="Windows and macOS">
</p>

<p align="center">
  <b>The top alternative to OpenAI Skydive. Speak, it listens. Voice and screen agent for Windows that works with any model.</b>
</p>

---

TheZero watches your screen, listens with local voice activity detection, and executes multi-step actions across desktop apps and browsers. Instant commands (opening sites/apps, scrolling, tab control, clicks, volume) run in milliseconds without a model call, while complex tasks stream actions line by line through a safety gate.

## Architecture

```mermaid
flowchart LR
    M[Mic + Screen Capture] --> V[Local VAD + Wake / Hotkey]
    V -->|ambient stays local| S[Hybrid STT: Cloud or Offline]
    S --> I[Intent Router]
    I -->|shortcut / open / click| E[Executor: SendInput + UIA]
    I -->|multi-step task| B[Vision Planner + Safety Gate]
    B --> E
    U[Esc twice / Stop / Talk barge-in] -.->|interrupt| E
```

- **Local ambient privacy**: Ambient microphone audio never leaves your machine. Audio is transcribed locally via offline models (`parakeet:v3`, `whisper-local`) when available, or stays local-VAD-only until activated via hotkey or click.
- **Floating Windows overlay + dashboard**: Always-on-top orb showing live state (`ambient`, `listening`, `thinking`, `acting`, `speaking`, `confirming`), audio waveform, live partial transcript, spoken TTS toggle, and a local Control Center (`127.0.0.1:8768`) with Windows DPAPI key encryption.
- **Safety gate & hardware kill switch**: Actions route through `SafetyGate` (`local` risk checker or structured LLM check). Press **Esc twice** within 1 second anytime, or start speaking, to stop execution.

## Quick Start (Windows)

Requires Python 3.11+.

```powershell
git clone https://github.com/arshad-muhammad/thezero.git
cd thezero
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -e ".[dev,voice]"
```

Launch the Control Center dashboard and floating overlay:

```powershell
.\.venv\Scripts\thezero.exe ui
```

1. Open the Control Center page (`http://127.0.0.1:8768`) to pick your provider (`gemini:gemini-3.1-flash-lite`, `openai:*`, `anthropic:*`, `openrouter:*`, `ollama:*`) and save your API key (encrypted with Windows DPAPI).
2. Click the floating orb or press **Ctrl + Space** to start speaking.
3. Say **stop** anytime to halt an action or interrupt spoken replies, or **go to sleep** to return to ambient standby.

### Optional: Offline Wake Word & Local STT

For offline `"TheZero"` wake-word detection and ~100 ms local speech recognition without cloud STT calls:

```powershell
.\.venv\Scripts\python.exe -m pip install -e ".[local-stt]"
.\.venv\Scripts\thezero.exe speech-model install parakeet:v3
```

Then choose **Parakeet v3 (Offline on this PC)** in the Control Center.

## CLI Usage

```powershell
# Inspect environment, screen capture, and configured keys
.\.venv\Scripts\thezero.exe doctor

# Dry-run without clicking (uses built-in demo script if no key is set)
.\.venv\Scripts\thezero.exe run --dry-run --provider fake:demo --decider local --text "open notepad and type hello"

# Live execution with Gemini
$env:GEMINI_API_KEY = "your-key"
.\.venv\Scripts\thezero.exe run --live --provider gemini:gemini-3.1-flash-lite --decider local --text "open YouTube"

# Run the headless WebSocket brain server
.\.venv\Scripts\thezero.exe serve
```

## Web Portal (`freefall-web`)

The Next.js landing page and BYOK configuration portal live in `freefall-web/`.

```powershell
cd freefall-web
npm install
npm run dev
```

Open `http://localhost:3000`.

## Voice Commands & Shortcuts

Simple desktop instructions bypass the Vision LLM completely:

| Intent | Examples |
| :--- | :--- |
| Apps & folders | `open Chrome`, `open Notepad`, `open Downloads` |
| Websites | `open YouTube`, `open ChatGPT`, `open GitHub`, `open Gmail` |
| Browser navigation | `next tab`, `previous tab`, `close that tab`, `actually go back`, `reload` |
| Page actions | `scroll down`, `scroll up a lot`, `zoom in`, `click this link` |
| Audio & system | `turn down the volume`, `turn up the volume`, `mute` |
| Interrupt & control | `stop`, `cancel`, `pause listening`, `go to sleep` |

Multi-step tasks (`"open Chrome and search AI news"`, `"open the first result"`, `"summarize this page"`) keep foreground window context and conversation history across turns.

## Providers

| Vendor | Example Spec | Notes |
| :--- | :--- | :--- |
| Google Gemini | `gemini:gemini-3.1-flash-lite` | Vision + SSE + Gemini STT |
| OpenAI | `openai:gpt-4o` | Vision + `gpt-4o-mini-transcribe` |
| Anthropic | `anthropic:claude-haiku-4-5` | Vision planner |
| OpenRouter | `openrouter:google/gemini-3.1-flash-lite` | Multi-model routing |
| Local LLMs | `ollama:qwen3-vl:8b` | Ollama, LM Studio, vLLM, OpenAI-compatible |
| Local STT | `parakeet:v3`, `whisper:small`, `whisper-local` | Offline speech recognition |
| Test / Demo | `fake:demo` | Scripted responses, no API key needed |

## Repository Layout

```text
src/thezero/
  audio/          Continuous VAD, hybrid STT, intent router, TTS barge-in
  desktop/        Floating overlay (Tkinter), Control Center HTTP UI, DPAPI secrets
  act/            Windows SendInput backend, app/URL launcher, keymaps
  brain/          Streaming vision-action planner loop
  capture/        MSS / ScreenCaptureKit change-gated frame capture
  providers/      Thin HTTP/SSE adapters for Gemini, OpenAI, Anthropic, Ollama
  safety/         SafetyGate risk checks and Esc x2 KillSwitch
freefall-web/     Next.js landing page and user setup portal
clients/          Native macOS Swift companion and Windows Rust client crates
tests/            Pytest suites for voice pipeline, instant shortcuts, desktop UI, safety
```

## Tests

```powershell
.\.venv\Scripts\python.exe -m pytest tests/test_realtime_voice.py tests/test_windows_open_and_desktop.py tests/test_instant_shortcuts.py
```

## License

MIT. See [LICENSE](LICENSE).
