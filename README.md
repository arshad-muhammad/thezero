<p align="center">
  <img src="assets/logos/logo-text.png" alt="TheZero" width="320">
</p>

<p align="center">
  <a href="LICENSE"><img src="https://img.shields.io/badge/license-MIT-blue" alt="License: MIT"></a>
  <img src="https://img.shields.io/badge/python-3.11%2B-blue" alt="Python 3.11+">
  <img src="https://img.shields.io/badge/platform-Windows%2011%20%7C%20macOS-black" alt="Windows 11 and macOS">
  <img src="https://img.shields.io/badge/mode-Offline%20First-green" alt="Offline First">
</p>

<p align="center">
  <b>Your calm, voice-controlled desktop companion. Speak naturally — TheZero sees your screen, gets things done, and works offline without needing an API key.</b>
</p>

---

## What Is TheZero?

TheZero is a lightweight desktop assistant with a friendly, pearl-white 3D floating mascot named **ZERO**. You can talk to it or type requests, and it helps you control your computer, manage windows and files, browse the web, and remember your preferences.

- **Works offline out of the box** — Everyday commands run locally on your PC using built-in Windows speech and automation. No API key or paid account required.
- **Understands what's on your screen** — Reads buttons, links, tabs, fields, and text so it clicks the right thing instead of blindly guessing coordinates.
- **Talks like a normal assistant** — Keeps track of follow-ups like *"open the first result"*, *"go back and open the third one"*, or *"move it to Documents"*.
- **Remembers what you tell it** — Stores approved preferences, project folders, and reusable workflows in a private local database on your PC.
- **Safe and interruptible** — Press **Esc twice** (or say **"stop"**) anytime to halt immediately. Dangerous actions ask for your confirmation first.

---

## What You Can Say

| Everyday Task | Example Phrases |
| :--- | :--- |
| **Open apps & sites** | *"Open Chrome"*, *"Launch Notepad"*, *"Open Downloads"* |
| **Browse & tabs** | *"Search for React tutorials"*, *"Open the first link"*, *"Go back and open the third one"*, *"Mute this tab"*, *"Switch to my third Chrome profile"* |
| **Manage windows** | *"Minimize everything"*, *"Put Chrome on the left"*, *"Center this window"*, *"Bring VS Code forward"* |
| **Files & folders** | *"Create a folder called College in Downloads"*, *"Rename old.txt to new.txt"*, *"Move it to Documents"* |
| **Type & edit** | *"Type the words open Chrome in Notepad"*, *"Select all"*, *"Copy"*, *"Undo"* |
| **System controls** | *"Set brightness to 50"*, *"Turn Bluetooth status on"*, *"Turn Wi-Fi off"*, *"Mute"*, *"Take a screenshot"* |
| **Quick questions** | *"What day is it?"*, *"What's today's date?"*, *"What's on my screen?"* |
| **Control TheZero** | *"Pause listening"*, *"Resume"*, *"Stop"*, *"Actually, open the second one"* |

---

## Quick Start (Windows 11)

You only need **Python 3.11 or newer**.

```powershell
git clone https://github.com/arshad-muhammad/thezero.git
cd thezero
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -e ".[dev,voice]"
```

Start the companion and local dashboard:

```powershell
.\.venv\Scripts\thezero.exe ui
```

1. **ZERO** appears on your desktop, and the Control Center opens at `http://127.0.0.1:8768`.
2. It already works **offline** right away (`local:offline` + Windows speech).
3. Click **ZERO** or press **Ctrl + Space** to speak.
4. *(Optional)* Add a Gemini, OpenAI, Anthropic, OpenRouter, or Ollama key inside the Control Center if you want cloud AI for complex questions or reading charts. Keys are encrypted locally with Windows DPAPI.

---

## Safety & Privacy

- **Private by default** — Your microphone stays local until you activate it. Paused mode blocks ambient listening.
- **No hidden passwords** — Password fields are never read, typed into, or saved to memory.
- **Confirmation for risky actions** — Deleting files, overwriting files, disabling Wi-Fi/Bluetooth, sending/submitting, and running destructive terminal commands require your approval.
- **Instant takeover** — Press **Esc twice** or move the mouse/type to stop TheZero immediately.
- **No credentials in logs** — API keys and tokens are automatically scrubbed before anything is logged.

---

## Optional AI Models

TheZero is offline-first and model-agnostic. Add a model only if you want one:

| Option | Example | When to Use |
| :--- | :--- | :--- |
| **Offline (Default)** | `local:offline` | Fast everyday desktop control, zero cost, no key |
| **Google Gemini** | `gemini:gemini-3.1-flash-lite` | Complex visual questions & live voice |
| **OpenAI** | `openai:gpt-4o` | Vision planning & realtime voice |
| **Anthropic** | `anthropic:claude-haiku-4-5` | Vision planning |
| **Local LLMs** | `ollama:qwen3-vl:8b` | Self-hosted private AI on your own GPU |

---

## Project Layout

```text
src/thezero/
  audio/          Voice listening, interruption (barge-in), and spoken replies
  capture/        Screen reading, OCR, visual layout, and change detection
  act/            Safe mouse/keyboard, UI Automation, windows, hardware & browser control
  apps/           Dedicated integrations (Chrome, Edge, Explorer, VS Code, Terminal, Notepad, Office)
  desktop/        ZERO mascot companion, Control Center dashboard, encrypted key storage
  live/           Optional realtime cloud voice sessions (Gemini, OpenAI, Qwen)
  safety/         Risk checks and Esc x2 kill switch
  operator.py     Connects perception, context, actions, memory, and safety
  task_context.py Follow-up references ("it", "that tab", "third one") and task state
  memory_store.py Private local SQLite memory with categories, expiry & secret blocking
  routine_store.py / skills.py   Reusable saved workflows and custom skills
  proactive.py    Opt-in background tasks, smart notifications & reminders
  sync.py         Device pairing, permissions & cross-device sync hub
  diagnostics.py  Health, latency & resource tracking
zero-mascot/      Procedural 3D pearl-white ZERO mascot (Three.js)
freefall-web/     Optional Next.js landing page and web account portal
docs/             Detailed guides, test reports & release notes
tests/            Automated test suites
```

---

## Running Tests

```powershell
# Run the core desktop, voice, memory, visual, skills & sync tests
.\.venv\Scripts\python.exe -m pytest tests/test_sync_phase12.py tests/test_skills_phase11.py tests/test_visual_intelligence.py tests/test_proactive_phase9.py tests/test_memory_phase8.py tests/test_conversation_engine.py tests/test_phase6_hardening.py tests/test_app_intelligence.py tests/test_task_context.py tests/test_action_engine.py tests/test_universal_operator.py
```

---

## Learn More

- [Production Release Report](docs/PRODUCTION_RELEASE_REPORT.md) — Architecture map, benchmarks, security summary & honest platform status
- [Windows Compatibility](docs/WINDOWS_COMPATIBILITY.md) — Hardware controls (brightness, Bluetooth, Wi-Fi) & browser notes
- [Custom Skills Guide](docs/PHASE11_CUSTOM_SKILLS.md) — Building and versioning reusable workflows
- [Long-Term Memory](docs/PHASE8_MEMORY_AND_PERSONALISATION.md) — How preferences, projects, and privacy controls work
- [Cross-Device Ecosystem](docs/PHASE12_CROSS_DEVICE_ECOSYSTEM.md) — Pairing, permissions, and current platform status

---

## Honest Scope

TheZero works best today as a **Windows 11 desktop assistant**. The Next.js web portal (`freefall-web/`) is included for account sign-in and future sync, and the cross-device sync protocol is ready — native Android/iOS mobile apps and a hosted cloud relay are not built yet.

## License

MIT. See [LICENSE](LICENSE).
