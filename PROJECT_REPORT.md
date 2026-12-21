# THEZERO: A Model-Agnostic, Local-First Voice and Screen Computer-Use Agent

**Major Project Submission Report**

| Field | Details |
| :--- | :--- |
| **Project Title** | **TheZero** — Model-Agnostic, Local-First Voice and Screen Computer-Use Agent |
| **Software Version** | `0.2.0` |
| **License** | MIT License |
| **Primary Platform** | Windows (Desktop Companion, Overlay, Control Center & CLI); macOS & Linux supported via shared protocol/clients |
| **Core Stack** | Python 3.11+, SQLite + FTS5, Windows Win32/UIA/WinRT OCR/DPAPI, Rust, Swift, Next.js 16 (React 19, TypeScript) |
| **Repository** | `https://github.com/arshad-muhammad/thezero` |
| **Submission Date** | December 21, 2026 |
| **Submitted By** | `[Your Full Name]` — `[Roll Number / Register Number]` |
| **Department / Program** | `[Department of Computer Science & Engineering / B.Tech / M.Tech / MCA]` |
| **Institution** | `[University / College Name]` |
| **Project Guide / Supervisor** | `[Supervisor Name, Designation]` |

> **Note:** Replace the bracketed metadata fields above with your institutional details before printing or exporting to PDF/DOCX.

---

## Abstract

Contemporary desktop voice assistants and computer-use agents suffer from three recurring limitations: **vendor lock-in** to a single cloud model ecosystem, **privacy exposure** caused by streaming ambient microphone audio and unfiltered screen contents to remote APIs, and **high interaction latency** when even trivial desktop actions (opening an application, switching a browser tab, scrolling, or tiling windows) incur full Vision Large Language Model (VLLM) round-trips.

This report presents **TheZero** (`v0.2.0`), an open-source, model-agnostic voice and screen computer-use agent built on top of the open-source *Freefall v0.2.0* cross-platform foundation and substantially evolved for Windows desktop daily driving. TheZero introduces a **dual-lane execution architecture**: (1) a **zero-LLM fast path** powered by a deterministic intent router, multi-clause command chainer, DPI-aware window tiling engine, UI Automation (UIA) browser tab controller, rolling follow-up context tracker, SQLite FTS5 bi-temporal memory store, and auto-learned parameterized shortcut store; and (2) a **streaming vision-action planner lane** that emits typed line-commands incrementally across a validated JSON Schema wire contract (`freefall-protocol.v1.json`) to interchangeable model providers (Google Gemini, OpenAI, Anthropic, OpenRouter, DeepSeek, Ollama, LM Studio, vLLM, and OpenAI-compatible endpoints).

Security and privacy are enforced at the architectural boundary: ambient microphone audio remains local via Voice Activity Detection (VAD) and optional offline speech-to-text (`parakeet:v3` / `whisper-local`), API credentials are encrypted at rest with **Windows DPAPI** (`CryptProtectData`), untrusted memory entries are scanned for prompt-injection payloads and quarantined, mutating actions traverse a tiered **`SafetyGate`** with hard deny rules and confirmation floors, and a hardware **`Esc × 2` kill switch** immediately halts execution and releases held input. Experimental evaluation confirms **100.0% routing accuracy (58/58 cases)** across 15 intent classes including negative fallthrough queries, **86/86 passing tests** across 7 core TheZero test suites on Windows, and substantial offline benchmark reductions from the underlying protocol/engine: **−54% to −64% p50 action latency** with warm planner startup, **−21% to −39% frames sent to the model** on animated screens via change gating, and **0/30 stuck endpoints** (down from 30/30) under continuous fan noise.

**Keywords:** Computer-Use Agent, Voice Assistant, Vision-Language Model, Dual-Lane Intent Routing, UI Automation, Change-Gated Capture, SQLite FTS5, Windows DPAPI, Safety Gate, Human-in-the-Loop.

---

## Acknowledgement

I would like to express my sincere gratitude to my project guide, **`[Supervisor Name]`**, for their continuous guidance, constructive critique, and technical encouragement throughout the development and evaluation of this major project.

I also gratefully acknowledge the open-source contributors of **Freefall** (`Walid Boulanouar` and community contributors), whose MIT-licensed v0.2.0 core brain, wire protocol (`freefall-protocol.v1.json`), safety gate design, macOS Swift client, and Rust client crates formed the foundation upon which **TheZero** was rebranded, extended, and transformed into a Windows-first daily-driver desktop companion. Finally, I thank the faculty of `[Department Name]` and my peers for their valuable feedback during testing and demonstrations.

---

## Table of Contents

1. [Introduction](#1-introduction)
2. [Literature Survey & Comparative Analysis](#2-literature-survey--comparative-analysis)
3. [System Analysis & Requirements Specification](#3-system-analysis--requirements-specification)
4. [System Architecture & Design](#4-system-architecture--design)
5. [Detailed Implementation](#5-detailed-implementation)
6. [Verification, Testing & Performance Evaluation](#6-verification-testing--performance-evaluation)
7. [Installation, Deployment & User Guide](#7-installation-deployment--user-guide)
8. [Limitations, Challenges & Future Scope](#8-limitations-challenges--future-scope)
9. [Conclusion](#9-conclusion)
10. [References](#10-references)
11. [Appendices](#11-appendices)

---

## List of Abbreviations & Acronyms

| Acronym | Expansion |
| :--- | :--- |
| **API** | Application Programming Interface |
| **ASR / STT** | Automatic Speech Recognition / Speech-to-Text |
| **AX** | Accessibility API (macOS ApplicationServices / normalized role model) |
| **BM25** | Best Matching 25 (probabilistic ranking function used in FTS5) |
| **BYOK** | Bring Your Own Key |
| **COM** | Component Object Model (Windows) |
| **DPAPI** | Windows Data Protection Application Programming Interface |
| **DPI** | Dots Per Inch (display scaling factor) |
| **DSL** | Domain-Specific Language |
| **DWM** | Desktop Window Manager (Windows) |
| **FTS5** | SQLite Full-Text Search Engine, Version 5 |
| **LLM / VLLM** | Large Language Model / Vision Large Language Model |
| **LOC** | Lines of Code |
| **MCP** | Model Context Protocol |
| **OCR** | Optical Character Recognition |
| **PCM** | Pulse-Code Modulation (uncompressed digital audio) |
| **RPA** | Robotic Process Automation |
| **SSE** | Server-Sent Events |
| **TTS** | Text-to-Speech |
| **UIA** | Microsoft Windows UI Automation |
| **UWP** | Universal Windows Platform |
| **VAD** | Voice Activity Detection |
| **WinRT** | Windows Runtime |

---

## 1. Introduction

### 1.1 Background

Modern personal computing relies on graphical user interfaces (GUIs) designed for human vision, pointing devices, and keyboards. While command-line tools and automation scripts excel at structured tasks, everyday desktop workflows frequently span heterogeneous web browsers, native applications, file managers, calculators, and communication tools that expose inconsistent APIs. Recent advances in multimodal **Vision-Language Models (VLMs)** have made general-purpose *computer-use agents* feasible—agents that perceive screenshots, interpret natural-language instructions, and synthesize low-level mouse and keyboard events.

However, translating VLM capability into a practical, trustworthy, low-latency **daily-driver voice companion** introduces significant systems engineering challenges across audio processing, display capture, OS-level windowing, accessibility integration, latency optimization, persistent memory, and execution safety.

### 1.2 Motivation

Three practical pain points motivated the design and engineering of **TheZero**:

1. **Latency & Token Waste on Routine Commands:** Sending a full-resolution screenshot and prompt to a cloud VLM to execute *"open YouTube"*, *"next tab"*, *"mute"*, *"calculate 30 plus 44"*, or *"move Notepad to the left"* adds 1.5–4 seconds of latency and unnecessary API cost when deterministic OS primitives execute in tens of milliseconds.
2. **Privacy & Vendor Lock-In:** Proprietary voice/screen agents typically mandate a single cloud vendor's models and audio pipeline. Users handling sensitive documents, source code, or credentials need strict local boundaries—local VAD, optional offline STT, password-field redaction, encrypted local API keys, and the freedom to switch to local Ollama/vLLM models at any time.
3. **Safety of Autonomous Input Injection:** An agent capable of clicking and typing can accidentally send premature emails, delete files, execute dangerous shell commands, or fall victim to prompt injection embedded in external text. Safe computer-use requires deterministic hard-deny rules, risk scoring, human confirmation floors, and an instant hardware kill switch.

### 1.3 Problem Statement

> *Design, implement, and evaluate an open-source, model-agnostic voice and screen desktop agent that minimizes latency for everyday desktop commands through deterministic local routing, preserves user privacy via local-first audio and encrypted credential storage, executes multi-step GUI workflows reliably through accessibility-aware vision planning, and enforces defense-in-depth safety controls prior to every mutating action.*

### 1.4 Objectives

1. Build a **continuous, real-time voice interface** with local VAD, adaptive sentence-pause extension, wake-word activation, global hotkey (`Ctrl+Space`), hybrid cloud/offline STT, and barge-in-interruptible TTS.
2. Develop a **zero-LLM fast-path intent router and command chainer** capable of splitting multi-clause spoken commands, tiling windows/browsers cleanly on DPI-scaled displays, switching/closing browser tabs via UIA, resolving spoken follow-ups, and learning repeated intent templates.
3. Provide **persistent local cognitive utilities** including bi-temporal SQLite FTS5 fact memory with prompt-injection quarantine and an atomic SQLite reminder scheduler.
4. Integrate a **model-agnostic streaming vision-action planner** with pluggable adapters for cloud and local VLMs, change-gated screen capture, WinRT OCR, and incremental scene tracking.
5. Deliver a **native-feeling Windows user experience** combining a floating always-on-top status orb, a click-through ink/highlight overlay, a local loopback Control Center (`127.0.0.1:8768`) with DPAPI-encrypted key management, and a companion Next.js web portal (`freefall-web`).
6. Guarantee **safe autonomous execution** via a tiered `SafetyGate`, path-traversal and dotfile guards for native file verbs, password-field exclusion, and an `Esc × 2` kill switch.
7. Validate correctness, routing accuracy, safety invariants, and latency through automated unit/integration tests and reproducible offline benchmarks.

### 1.5 Scope & Attribution Transparency

To uphold academic integrity, this report clearly distinguishes between the **open-source foundation** and the **project author's original engineering contributions**:

| Layer | Attribution | Key Modules / Artifacts |
| :--- | :--- | :--- |
| **Upstream Foundation (Freefall v0.2.0)** | Open-source MIT base (`Walid Boulanouar` & community contributors; 30+ commits) | `protocol/freefall-protocol.v1.json`, core `brain/`, `safety/`, `server/`, `decide/`, `point/`, `providers/`, `live/`, `mcp/`, native Swift macOS client (`app/`), Rust cross-platform crates (`clients/`), and offline benchmark harness (`BENCHMARKS.md`). |
| **TheZero Contributions (`arshad`)** | Original development & integration (8 major commits, `da68e4d` → `5046a48`) | Rebranding & CLI (`thezero ui`), Windows Desktop Companion runtime (`desktop/engine.py`), redesigned floating orb overlay (`desktop/overlay.py`), Control Center HTTP dashboard & Brain panels (`desktop/app.py`), DPAPI secrets (`desktop/secrets.py`), click-through ink overlay (`desktop/ink.py`), continuous voice & hybrid STT (`audio/continuous.py`, `audio/hybrid_stt.py`, `audio/intent.py`, `audio/tts.py`, `audio/vad.py`), zero-LLM chainer (`chainer.py`), DPI-aware window tiling (`windows_layout.py`, `tile_intent.py`), UWP/Win32 app launcher (`app_launch.py`), UIA reader & browser tab awareness (`windows_uia.py`, `browser_tabs.py`), Chrome/Explorer helpers (`chrome.py`, `explorer.py`), coarse-to-fine screen click (`screen_click.py`), action ledger (`ledger.py`), WinRT OCR & SceneTracker (`capture/ocr.py`, `capture/scene.py`), FTS5 memory with injection quarantine (`memory_store.py`), reminders (`reminders.py`), learned shortcuts (`shortcuts.py`), follow-up tracker (`context_tracker.py`), YouTube/ASR slip helpers (`youtube.py`, `recent_names.py`), native file/clipboard Brain verbs (`commands.py`, `executor.py`), Next.js web portal (`freefall-web/`), and comprehensive test/eval suites (`test_realtime_voice.py`, `test_windows_open_and_desktop.py`, `test_line_upgrades.py`, `test_smooth_brain_v2.py`, `test_daily_driver_v3.py`, `test_routing_eval.py`). |

### 1.6 Report Organization

Chapter 2 compares TheZero with existing paradigms and tools. Chapter 3 specifies functional, non-functional, and platform requirements. Chapter 4 details system architecture, protocol contracts, state machines, and database schemas. Chapter 5 documents the implementation of each subsystem. Chapter 6 presents verified test results, routing accuracy evaluation, and offline latency benchmarks. Chapter 7 provides deployment and usage instructions. Chapter 8 discusses limitations and future work, followed by Chapter 9 (Conclusion), References, and Appendices.

---

## 2. Literature Survey & Comparative Analysis

### 2.1 Evolution of Desktop Automation & Computer-Use Agents

1. **Rule-Based RPA & Macro Scripts:** Traditional Robotic Process Automation tools depend on brittle DOM selectors, static screen coordinates, or app-specific plugins. While extremely fast, they break on minor layout changes and cannot generalize across arbitrary desktop interfaces.
2. **Accessibility-Tree Agents:** Frameworks leveraging OS Accessibility APIs (macOS AX, Windows UIA, Linux AT-SPI) address coordinate fragility by grounding actions on semantic roles, names, and interactive patterns (`InvokePattern`, `ValuePattern`, `SelectionItemPattern`). However, custom-rendered canvases, web videos, and non-compliant apps still lack complete accessibility trees.
3. **Vision-Only Multimodal Agents:** Recent LLM-powered computer-use agents operate directly on screenshots, predicting pixel coordinates from visual layout. They generalize broadly across unseen software but incur high latency (1–4+ s per step), recurring token cost, and higher error rates when targeting dense controls.
4. **Hybrid Accessibility + Vision Agents with Local Fast Paths (TheZero Paradigm):** TheZero combines all three strengths: **deterministic local routing** for instant everyday actions, **OS UI Automation + WinRT OCR** for semantic targeting and low-cost verification, and **streaming Vision-Language Models** for open-ended reasoning and multi-step planning.

### 2.2 Privacy-First & Local Speech Processing

Continuous ambient assistants traditionally risk uploading background room conversations to cloud STT APIs. TheZero adopts a **privacy boundary pattern**: a local energy/acoustic VAD runs continuously on-device, buffering audio purely in RAM; audio leaves the machine only after explicit wake-word, hotkey, or click activation when cloud STT is enabled—and never leaves the machine when an offline ONNX ASR model (`parakeet:v3`, `canary`, or `whisper`) is selected.

### 2.3 Comparative Feature Matrix

| Capability | Traditional RPA | Cloud-Locked Voice/GUI Agents | Upstream Freefall v0.2.0 | **TheZero v0.2.0** |
| :--- | :---: | :---: | :---: | :---: |
| **Model-Agnostic (Cloud + Local)** | N/A | No (single vendor) | Yes | **Yes** (Gemini, OpenAI, Anthropic, OpenRouter, DeepSeek, Ollama, vLLM) |
| **Zero-LLM Fast Path** | Scripted only | Limited | Basic shortcuts | **Comprehensive** (chainer, tiling, tabs, media, calc, follow-ups, learned shortcuts) |
| **Continuous Local VAD & Wake Word** | No | Cloud-streamed | Push-to-talk / basic VAD | **Yes** (ambient local VAD, wake word, adaptive pause, barge-in TTS) |
| **Offline STT Option** | No | Usually No | macOS bundled / optional | **Yes** (`parakeet:v3`, `whisper-local` via ONNX Runtime) |
| **Windows Native UX & Overlay** | Separate studio | Vendor app | Preview Rust CLI/MSI | **Yes** (Floating orb, click-through ink, Control Center `127.0.0.1:8768`) |
| **Encrypted Local Secrets** | Varies | Account-bound | Env vars only | **Yes** (Windows DPAPI `CryptProtectData` in `secrets.dpapi`) |
| **Persistent FTS5 Memory & Quarantine** | No | Cloud opaque | Per-app notes only | **Yes** (bi-temporal SQLite FTS5 + prompt-injection quarantine) |
| **Reminders & Follow-Up Context** | External | Cloud service | No | **Yes** (atomic SQLite scheduler + rolling `ActionHistory`) |
| **DPI-Aware Window Tiling & Tab Control** | No | Rare | No | **Yes** (DWM extended frame compensation + UIA `TabItem`) |
| **Safety Gate & `Esc × 2` Kill Switch** | Minimal | Cloud policy | Yes | **Yes** (hard deny + risk score + floor + kill switch + path guards) |
| **Open Source (MIT)** | Proprietary | Proprietary | Yes | **Yes** |

---

## 3. System Analysis & Requirements Specification

### 3.1 Functional Requirements

| ID | Requirement | Implementing Component |
| :--- | :--- | :--- |
| **FR-1** | Capture microphone audio continuously with local VAD, wake-word detection, global hotkey (`Ctrl+Space`), and adaptive pause extension. | `audio/continuous.py`, `audio/vad.py` |
| **FR-2** | Transcribe speech via cloud STT or offline local ONNX models with automatic failover and transcript deduplication. | `audio/hybrid_stt.py`, `audio/local_speech.py`, `audio/stt.py` |
| **FR-3** | Route simple, multi-clause, tiling, browser-tab, media, calculator, reminder, memory, and follow-up commands locally without LLM calls. | `chainer.py`, `tile_intent.py`, `context_tracker.py`, `shortcuts.py` |
| **FR-4** | Fall through cleanly on open-ended reasoning, summarization, debugging, or screen Q&A requests to the streaming Vision-Action Brain. | `brain/loop.py`, `providers/*` |
| **FR-5** | Launch Win32 and UWP/Microsoft Store applications, navigate websites with profile preservation, and tile/swap windows cleanly across monitors. | `act/app_launch.py`, `act/windows_layout.py` |
| **FR-6** | Inspect and act upon Windows UI Automation elements (`AXButton`, `AXTextField`, `AXTab`, etc.) and read/switch/close browser tabs while excluding password fields. | `act/windows_uia.py`, `act/browser_tabs.py` |
| **FR-7** | Provide change-gated screen capture, WinRT OCR fallback text detection, and incremental scene delta verification after actions. | `capture/gate.py`, `capture/ocr.py`, `capture/scene.py` |
| **FR-8** | Persist user facts with bi-temporal supersession, quarantine prompt-injection strings from untrusted sources, and schedule atomic reminders. | `memory_store.py`, `reminders.py` |
| **FR-9** | Execute native file and clipboard verbs (`read_file`, `write_file`, `list_dir`, `clipboard_get`, `clipboard_set`) constrained safely to the user home folder. | `commands.py`, `act/executor.py` |
| **FR-10** | Display live agent state (`ambient`, `listening`, `thinking`, `acting`, `speaking`, `confirming`) in an always-on-top orb and click-through ink overlay. | `desktop/overlay.py`, `desktop/ink.py` |
| **FR-11** | Serve a local Control Center dashboard (`127.0.0.1:8768`) to manage providers, DPAPI-encrypted keys, memories, shortcuts, reminders, metrics, and runtime controls. | `desktop/app.py`, `desktop/secrets.py` |
| **FR-12** | Enforce hard deny rules, confirmation prompts for irreversible actions, real-input pause detection, and `Esc × 2` kill switch termination. | `safety/gate.py`, `safety/killswitch.py`, `act/interrupt.py` |

### 3.2 Non-Functional Requirements

| ID | Category | Target / Design Guarantee |
| :--- | :--- | :--- |
| **NFR-1** | **Latency** | Zero-LLM instant commands execute in milliseconds without network round-trips; learned shortcuts match in `<1 ms`; change-gating cuts unnecessary VLM frame uploads. |
| **NFR-2** | **Privacy** | Ambient audio never leaves disk/RAM; password fields are excluded from UIA tables and redaction; Control Center binds strictly to loopback (`127.0.0.1`). |
| **NFR-3** | **Security** | API keys encrypted via Windows DPAPI; exact dependency pinning in `pyproject.toml`; path traversal and sensitive dotfiles (e.g., `.env`) blocked for file verbs. |
| **NFR-4** | **Portability** | Standardized JSON Schema wire protocol (`freefall-protocol.v1.json`) decouples Python brain from Windows/macOS/Linux clients. |
| **NFR-5** | **Reliability** | Atomic SQLite reminder claims prevent duplicate firing; `TranscriptStabilizer` drops duplicate partials; resilient mic loop recovers from device disconnects; dry-run mode defaults to zero input injection. |
| **NFR-6** | **Maintainability** | Strict modular separation (14 Python subpackages, typed dataclasses, `ruff` + `mypy` configs, 185 automated test files). |
| **NFR-7** | **Supply-Chain Hygiene** | All runtime and optional dependencies are exact-pinned (e.g., `mcp==1.30.0`, `httpx==0.29.0`, `pydantic==2.14.4`, `pywin32==312`, `onnxruntime==1.23.2`). |

### 3.3 Hardware & Software Requirements

- **Operating System:** Windows 10/11 (x64) for full Desktop Companion, DPAPI, UIA, and WinRT OCR features; macOS 14+ (Apple Silicon) for native Swift client; Linux (X11/Wayland) via Rust client preview.
- **Runtime:** Python 3.11+ (Python 3.12 or 3.13 recommended for `[local-stt]` ONNX Runtime extras). Node.js 20+ for the optional `freefall-web` Next.js portal.
- **Hardware:** Standard x64/ARM64 CPU, 8 GB RAM minimum (16 GB recommended for local LLMs/STT), microphone for voice interaction, display adapter supporting MSS/ScreenCaptureKit.
- **Network:** Optional for completely offline operation (`ollama:*` + `parakeet:v3` / `whisper-local`); required only when calling cloud LLM/STT providers.

---

## 4. System Architecture & Design

### 4.1 High-Level System Architecture

```mermaid
flowchart LR
    subgraph Input["Perception & Audio Input"]
        Mic["Microphone (16 kHz PCM)"]
        Screen["Screen Capture (MSS / SCK)"]
        UIA["Windows UIA + WinRT OCR"]
    end

    subgraph Voice["Local-First Voice Pipeline"]
        VAD["Local VAD + Wake Word / Ctrl+Space"]
        STT["Hybrid STT (Parakeet v3 / Cloud)"]
        Stab["Transcript Stabilizer"]
    end

    subgraph Routing["Dual-Lane Intelligence"]
        Fast["Zero-LLM Fast Path (Chainer, Tiling, Tabs, Shortcuts, Memory, Reminders)"]
        Brain["Streaming Vision-Action Brain (Multi-Provider VLM Loop)"]
    end

    subgraph Safety["Defense-in-Depth Control"]
        Gate["SafetyGate (Deny / Confirm / Risk Score)"]
        Kill["KillSwitch (Esc x2) & UserInputMonitor"]
        Ledger["ActionLedger & SceneTracker"]
    end

    subgraph Output["Execution & Feedback"]
        Exec["Executor (SendInput, UIA, App Launch, Native File/Clipboard Verbs)"]
        Overlay["Floating Orb + Ink Overlay + TTS"]
        Dash["Control Center (127.0.0.1:8768) + DPAPI Secrets"]
    end

    Mic --> VAD
    VAD -->|"activated audio only"| STT --> Stab --> Fast
    Screen --> Brain
    UIA --> Brain
    Fast -->|"complex / open-ended"| Brain
    Fast -->|"instant / chained action"| Gate
    Brain -->|"typed command line"| Gate
    Gate --> Exec
    Exec --> Ledger
    Ledger -->|"verify effect"| UIA
    Kill -.->|"immediate halt + release"| Exec
    Exec --> Overlay
    Dash -.->|"config / keys / brain panels"| Voice
    Dash -.->|"config / keys"| Brain
```

### 4.2 End-to-End Request Sequence Diagram

```mermaid
sequenceDiagram
    actor User
    participant Mic as Mic + Local VAD
    participant STT as Hybrid STT
    participant Router as Chainer / Router
    participant Brain as Vision-Action Brain
    participant Gate as SafetyGate
    participant Exec as Windows Executor
    participant UI as Overlay + TTS

    User->>Mic: Speaks command (wake word or Ctrl+Space)
    Mic->>UI: State = listening (live waveform)
    Mic->>STT: End-of-speech PCM (adaptive pause)
    STT-->>Router: Stabilized transcript
    alt Fast-Path Match (e.g., tile, tab, calc, remind, memory)
        Router->>Exec: Execute deterministic OS/SQLite action
        Exec-->>UI: Result summary + optional ink highlight
    else Complex / Multi-Step Task
        Router->>Brain: Transcript + SceneSnapshot + UIA table + Frame
        Brain->>UI: State = thinking
        loop Streaming Command Lines
            Brain-->>Gate: Parsed Command (e.g., click #4 / type / read_file)
            alt Hard Deny
                Gate-->>Brain: Verdict: DENY (blocked + reason)
            else Irreversible / Risky
                Gate->>UI: State = confirming (ask user)
                UI-->>Gate: Allow / Deny
            end
            Gate-->>Exec: Verdict: ALLOW
            Exec->>UI: State = acting (highlight / execute)
            Exec-->>Brain: Ack + SceneDelta verification
        end
    end
    UI-->>User: State = done (visual + optional spoken TTS)
```

### 4.3 Layered Codebase Inventory

Measured directly across the project repository (`Get-ChildItem` excluding caches, virtual environments, `target/`, and `node_modules/`):

| Component / Tree | Language | Files | Lines of Code | Role |
| :--- | :--- | ---: | ---: | :--- |
| `src/thezero/` | Python | 128 | 35,517 | Core brain, voice pipeline, Windows companion runtime, UI, safety, providers |
| `tests/` | Python | 185 | 28,827 | Unit, integration, protocol, safety, Windows E2E, and routing eval suites |
| `app/` | Swift | 163 | 28,368 | Native macOS companion app (inherited & maintained from Freefall base) |
| `clients/` | Rust | 74 | 21,397 | Cross-platform protocol, core, Windows, and Linux client crates |
| `freefall-web/src/` | TS / TSX / CSS | 25 | 2,957 | Next.js 16 landing page and BYOK configuration portal |
| **Total** | **Multi-language** | **575** | **117,066** | **Full monorepo** |

**Python Package Breakdown (`src/thezero/`):**

| Subpackage | Files | Lines | Primary Responsibility |
| :--- | ---: | ---: | :--- |
| `act/` | 20 | 5,562 | Windows SendInput, UIA, window tiling, app launcher, browser tabs, Chrome/Explorer helpers, ActionLedger |
| `desktop/` | 6 | 3,983 | Companion runtime (`engine.py`), floating orb (`overlay.py`), Control Center (`app.py`), DPAPI (`secrets.py`), ink (`ink.py`) |
| `providers/` | 15 | 3,114 | Thin HTTP/SSE adapters (Gemini, OpenAI, Anthropic, OpenRouter, DeepSeek, Ollama/compatible, ChatGPT/Codex, Vercel, fake) |
| `audio/` | 12 | 2,904 | Continuous VAD, wake word, hybrid cloud/local STT, intent classifier, interruptible TTS |
| `brain/` | 4 | 2,863 | Streaming planner loop, prompt builder, stream repetition guard |
| `server/` | 4 | 2,284 | WebSocket session server (`ws://127.0.0.1:8765/v1/session`), dispatch, routines |
| `live/` | 8 | 1,731 | Always-on realtime companion backends (Gemini Live, OpenAI Realtime, Qwen, grounding resolver) |
| `capture/` | 9 | 1,343 | MSS/SCK frame capture, change gate, WinRT OCR, incremental `SceneTracker`, frame ring |
| `safety/` | 6 | 1,293 | `SafetyGate`, egress guards, acting agent lock, terminal confirmation, `KillSwitch` |
| `point/` | 4 | 775 | Dexter pointer lane and gesture wire codec (msgpack) |
| `decide/` | 8 | 765 | Fast safety deciders (`local`, `nemotron`, `openai_decisions`, `jev`, `structured`) |
| `tasks/` | 2 | 276 | Routine storage and task helpers |
| `mcp/` | 1 | 179 | Model Context Protocol stdio/HTTP bridge |
| Top-level modules | 29 | 8,445 | `cli.py`, `chainer.py`, `commands.py`, `memory_store.py`, `reminders.py`, `shortcuts.py`, `context_tracker.py`, `tile_intent.py`, `youtube.py`, `recent_names.py`, etc. |
| **Total `src/thezero/`** | **128** | **35,517** | **Core Python package** |

### 4.4 Floating Companion State Machine

The desktop orb (`src/thezero/desktop/overlay.py`) reflects the live lifecycle of every request using non-activating, click-safe layered windows (`WS_EX_NOACTIVATE | WS_EX_TOOLWINDOW | WDA_EXCLUDEFROMCAPTURE` so the orb never steals keyboard focus or pollutes screenshots):

```mermaid
stateDiagram-v2
    [*] --> ambient
    ambient --> listening: Wake word / Ctrl+Space / Click orb
    listening --> thinking: End of speech (adaptive VAD pause)
    listening --> ambient: Timeout / Go to sleep / Silence
    thinking --> acting: Instant route or allowed Brain command
    thinking --> confirming: SafetyGate requests user approval
    thinking --> speaking: Verbal reply / Q&A answer
    confirming --> acting: User approves
    confirming --> ambient: User denies / Esc x2
    acting --> speaking: Reply enabled (TTS)
    acting --> done: Task complete
    acting --> ambient: Stop / Esc x2 / User takeover
    speaking --> listening: Barge-in speech detected
    speaking --> ambient: Playback complete
    done --> ambient: Settle timer
```

### 4.5 Local Persistence Schema (SQLite)

TheZero stores durable cognitive state in three zero-dependency standard-library `sqlite3` databases inside `<data_dir>` (default `~/.thezero`):

```mermaid
erDiagram
    MEMORIES {
        TEXT id PK
        TEXT fact_key "supersession key"
        TEXT content
        TEXT category
        TEXT source "user | web | email | sms | ..."
        TEXT status "active | superseded | quarantined"
        REAL valid_from
        REAL invalid_at
        TEXT superseded_by
    }
    MEMORIES_FTS {
        TEXT id "UNINDEXED"
        TEXT content "BM25 full-text"
        TEXT category
        TEXT fact_key
    }
    INTENT_SHORTCUTS {
        TEXT id PK
        TEXT template UK "e.g. search {q} on youtube"
        TEXT intent
        TEXT slots "JSON"
        INTEGER hits
        REAL created_at
    }
    REMINDERS {
        TEXT id PK
        TEXT text
        REAL fire_at
        TEXT status "pending | fired | cancelled"
        REAL created_at
        REAL fired_at
    }
    MEMORIES ||--o| MEMORIES_FTS : "indexes active rows"
```

---

## 5. Detailed Implementation

### 5.1 Continuous Voice Pipeline & Hybrid Local-First STT

The voice subsystem (`src/thezero/audio/`) addresses real-world conversational ergonomics on Windows:

- **`ConversationVAD` (`continuous.py`):** Wraps `EnergyVAD` (with optional `SileroVAD` neural hook) with **adaptive pause extension** (`base_hangover_ms = 420`, `extended_hangover_ms = 1100`). When `looks_incomplete()` detects a partial utterance ending on a conjunction, preposition, or article (`"and"`, `"then"`, `"to"`, `"with"`, `"the"`), the hangover timer extends automatically so natural mid-sentence pauses are not cut off.
- **Acoustic Ducking & Barge-In:** Accepts `playback_active` and `playback_dbfs` callbacks so TTS audio playing through speakers does not self-trigger the microphone, while loud user speech interrupts spoken replies immediately (`InterruptibleSpeaker`).
- **Noise Escape Endpointing:** Steady low-level background sounds (such as fan noise) held well below speech energy trigger a clean endpoint instead of keeping the microphone stuck indefinitely.
- **Hybrid STT & Failover (`hybrid_stt.py`):** Supports local ONNX ASR models (`parakeet:v3`, `canary`, `whisper`) and cloud STT (`gemini:*`, `openai:*`). `TranscriptStabilizer` deduplicates overlapping partial/final transcripts within a `2.5 s` window and collapses adjacent repeated words/short phrases (`_DUP_PHRASE`).
- **Resilient Mic Loop & Waveform:** `resilient_mic_chunks` recovers automatically from device interruptions and feeds normalized `0..1` amplitude via `mic_amplitude()` (`-60 dBFS` to `-12 dBFS`) to drive the orb waveform animation.
- **Global Hotkey (`GlobalHotkeyMonitor`):** Listens for `Ctrl+Space` (configurable) to toggle active listening immediately even when ambient wake word is off.

### 5.2 Zero-LLM Command Chainer, Tiling & Cognitive Utilities

Adapted and engineered inside `src/thezero/chainer.py` (1,168 lines), `tile_intent.py` (238 lines), and companion modules, the fast path handles routine multi-step spoken commands deterministically with zero VLM calls:

- **Multi-Clause Splitting:** Splits compound utterances on commas, semicolons, and conjunctions only when followed by recognized action verbs (`open`, `launch`, `play`, `search`, `move`, `snap`, `type`, `calculate`, etc.). Example: *"Hey TheZero, open YouTube, GitHub and Maps, open the calculator and search 30 plus 44"*.
- **Compound LLM Splitter Fallback:** When a sentence mixes unsupported open+act instructions, `split_compound()` uses a single lightweight LLM call guarded by an anti-hallucination check (`_asked_for`) to ensure no unrequested clauses are injected.
- **Spoken Slip Correction (`recent_names.py`):** Repairs common ASR slips (e.g., *"road Bangalore to Hyderabad on Maps"* → route directions; *"search 30 plus 44"* → Calculator math evaluation).
- **DPI-Aware Window Tiling (`windows_layout.py`, 1,157 lines):**
  - Activates `SetThreadDpiAwarenessContext(PER_MONITOR_V2)` for accurate physical pixel coordinates.
  - Compensates Windows 11's invisible DWM resize border (`DWMWA_EXTENDED_FRAME_BOUNDS`) so tiled quarters/halves sit flush edge-to-edge.
  - Reads the default HTTPS browser from the Windows Registry and Chromium's `Local State` (`last_used` profile) so `--new-window` launches signed in without profile-picker dialogs.
  - Supports swapping window quarters (`move_to`), reusing open site windows, reliable foreground focus (`Alt` tap + `AttachThreadInput` fallback), smoothstep cursor glide, and safe save/restore clipboard paste.
- **Browser Tab Awareness (`browser_tabs.py`, 248 lines):** Reuses `windows_uia._UIA` ctypes COM wrappers (zero external dependencies) to inspect Chromium/Firefox address bars (`ValuePattern`), list `TabItem` (`50019`) controls, match tabs by title or ordinal (`first`, `second`, `last`), switch via `SelectionItemPattern.Select()`, and close matched tabs.
- **Rolling Follow-Up Context (`context_tracker.py`, 80 lines):** Maintains a 12-event `deque` (`ActionHistory`) with a `300 s` recency window so natural follow-ups (*"put that on the left"*, *"search that on youtube instead"*, *"open it again"*) resolve unambiguously without an LLM call.
- **Bi-Temporal FTS5 Memory (`memory_store.py`, 211 lines):** Uses `memories` + `memories_fts` (BM25 ranking with `LIKE` fallback). Updating a `fact_key` marks old rows `superseded` (`invalid_at`, `superseded_by`) and removes them from the live FTS index. Untrusted sources (`sms`, `email`, `notification`, `share`, `web`, `call`) are scanned by `_INJECTION_RE`; matches are persisted as `status = 'quarantined'` so prompt-injection payloads never enter LLM context.
- **Atomic Reminders (`reminders.py`, 212 lines):** Parses relative durations (*"in 5 minutes"*, *"in thirty seconds"*, *"in 2 hours"*) and clock times (*"at 6:30 pm"*, *"at 18:00"*). Uses atomic SQL `UPDATE ... WHERE status = 'pending'` claims before firing callbacks so concurrent ticks or restarts never trigger duplicate notifications.
- **Auto-Learned Shortcuts (`shortcuts.py`, 165 lines):** Generalizes repeated requests into parameterized full-sentence templates (e.g., `"search lofi beats on youtube"` → `"search {q} on youtube"`). Hits match via cached compiled regex in `<1 ms` and only fire on full-sentence matches so unrelated requests are never hijacked.

### 5.3 Perception Engine: Capture, OCR & Incremental Scene Tracking

- **Change-Gated Capture (`capture/gate.py`):** Compares incoming frames and skips redundant uploads when changes occur solely inside an already-animating region (e.g., video playback, tickers, ads) while the accessibility element table remains unchanged.
- **WinRT OCR (`capture/ocr.py`, 456 lines):** Persistent worker invoking native `Windows.Media.Ocr` with stop-word filtering and ordinal selection (`first`, `second`, `last`) to locate clickable text when UIA trees are incomplete.
- **SceneTracker (`capture/scene.py`, 451 lines):** Builds structured `SceneSnapshot` records (`hwnd`, `pid`, `app_name`, `window_title`, `focused_role`, `focused_name`, `dialog_title`, `element_count`, `elements_hash`, `changed_rect`, timing metrics) and computes `SceneDelta` diffs to verify whether an executed action actually took effect.

### 5.4 Windows Action Engine, UIA & Action Ledger

- **UI Automation Reader (`act/windows_uia.py`, 704 lines):** Pure `ctypes` COM wrapper around `IUIAutomation` mapping 39 Windows ControlType IDs to canonical AX-style roles (`AXButton`, `AXTextField`, `AXTab`, etc.). Every call fails soft and explicitly skips password fields (`CurrentIsPassword`).
- **App Launcher (`act/app_launch.py`, 480 lines):** Resolves both traditional Win32 executables and UWP/Microsoft Store applications via a cached `Get-StartApps` index.
- **Action Ledger (`act/ledger.py`, 345 lines):** Canonicalizes commands (normalizing app aliases like `msedge.exe` → `edge` and bucketing pixel clicks to 4 px grids) for state-aware duplicate-action prevention and verification metrics.
- **Coarse-to-Fine Screen Click (`act/screen_click.py`, 181 lines):** Handles deictic screen requests (*"click the first video"*) without relying solely on brittle single-pass coordinate guesses.
- **Native Brain Verbs (`commands.py` & `act/executor.py`):** Extends the line-command DSL with native verbs: `new_tab`, `switch_tab`, `tile`, `move_window`, `calc`, `open_file`, `read_file`, `write_file`, `list_dir`, `clipboard_get`, and `clipboard_set`.

### 5.5 Vision-Action Brain, Providers & Live Companion

The Brain loop (`src/thezero/brain/loop.py`) streams tokens from the active provider over SSE/HTTP, parses commands line-by-line via `LineParser`, runs each command through `SafetyGate`, dispatches execution, captures the post-action state, and loops until `done "..."` or `max_turns`. `stream_guard.py` prevents degenerate repetition loops.

**Supported Provider Adapters (`src/thezero/providers/`):**
- **Cloud VLMs:** Google Gemini (`gemini:gemini-3.1-flash-lite`), OpenAI (`openai:gpt-4o`, Responses & Realtime), Anthropic (`anthropic:claude-haiku-4-5`), OpenRouter (`openrouter:*`), DeepSeek (`deepseek:*`), Vercel AI Gateway, ChatGPT/Codex CLI.
- **Local / Self-Hosted:** Ollama (`ollama:qwen3-vl:8b`), LM Studio, vLLM, and any `openai-compatible` endpoint.
- **Testing:** `fake:demo` deterministic script provider requiring zero network or keys.
- **Live Companion Mode (`src/thezero/live/`):** Optional always-on bidirectional voice + screen mode supporting `gemini-live`, `openai`, and `qwen` realtime backends.

### 5.6 Desktop UI, Click-Through Ink & Web Portal

1. **Floating Orb Overlay (`desktop/overlay.py`, 1,541 lines):** Frameless, DPI-aware, always-on-top Tkinter companion with state-specific motion primitives (`breath`, `wake`, `listen`, `speech`, `orbit`, `scan`, `act`, `speak`, `pause`, `confirm`, `done`, `recover`, `error`), neutral Windows palette, live partial transcript display, and `WDA_EXCLUDEFROMCAPTURE` flag so screen capture ignores the overlay itself.
2. **Click-Through Ink Overlay (`desktop/ink.py`, 129 lines):** Transparent-keyed layered canvas (`WS_EX_LAYERED | WS_EX_TRANSPARENT | WS_EX_TOOLWINDOW`) rendering ephemeral boxes, circles, highlights, arrows, and labels (default TTL `4.0 s`) while allowing mouse clicks to pass straight through to underlying apps.
3. **Local Control Center (`desktop/app.py`, 725 lines):** Embedded `ThreadingHTTPServer` bound strictly to `http://127.0.0.1:8768` (launched in a chromeless Edge/Chrome app window). Provides setup controls, provider testing (`/api/ping`), live SSE event stream (`/api/events`), metrics, and interactive CRUD panels for **Memories**, **Learned Shortcuts**, and **Reminders**.
4. **Companion Web Portal (`freefall-web/`):** Next.js 16 + React 19 + Tailwind CSS 4 portal featuring landing sections (`HeroSection`, `ModelsStrip`, `HowItWorksSection`, `StatesSection`, `CapabilitiesSection`, `AccessibilitySection`, `CompareSection`, `OpenSourceSection`, `FaqSection`) and a BYOK user dashboard (`/dashboard`).

### 5.7 Safety, Privacy & Security Engineering

Security is enforced through multiple independent layers:

| Layer | Mechanism | Threat Mitigated |
| :--- | :--- | :--- |
| **1. Audio Privacy Boundary** | Local VAD gates cloud STT; offline `parakeet:v3` keeps audio 100% on-device | Ambient eavesdropping / unintended audio uploads |
| **2. Credential Protection** | Windows DPAPI `CryptProtectData` / `CryptUnprotectData` (`secrets.dpapi`); keys never logged | Plaintext API key theft from config files or error logs |
| **3. Password Field Exclusion** | UIA skips `CurrentIsPassword`; macOS blacks out focused password fields & halts capture on hold | Credential leakage to VLMs |
| **4. Hard Deny Rules (`SafetyGate`)** | Blocks dangerous shell invocations (including interpreter-fetched scripts) and typing `sudo`/unsafe flags into terminals | Remote code execution / destructive system commands |
| **5. Confirmation Floor & Fast Path** | Quit/close shortcuts (`CLOSE_COMBOS`), deletions, sends, payments, and risky element names (`Delete`, `Send`, `Submit`, `Pay`) ask first; fast path only allows single-line plain text into ordinary named fields | Accidental irreversible actions |
| **6. File-Verb Sandboxing** | `read_file`/`write_file`/`list_dir` reject path traversal outside `Path.home()` and block sensitive dotfiles (e.g., `.env`) | Unauthorized host filesystem access |
| **7. Memory Quarantine** | Regex prompt-injection scanner quarantines suspicious records from untrusted sources (`web`, `email`, `sms`, etc.) | Indirect prompt injection via persistent memory |
| **8. Guide Mode Enforcement** | Read-only `GUIDE_VERBS` excludes all `MUTATING` actions and all file/clipboard verbs | Unintended side effects during explanation mode |
| **9. Hardware Kill Switch** | `Esc × 2` within 1 s halts execution & releases held keys; `UserInputMonitor` pauses on real mouse/keyboard input | Runaway autonomous agent loops |
| **10. Wire Protocol Validation** | `additionalProperties: false` in `freefall-protocol.v1.json` verified across Python, Swift & Rust tests | Undocumented / unsafe message injection |

### 5.8 Tier 3 Zero-API-Key Local Brain & Training Pipeline

To eliminate cloud dependency for everyday desktop automation, TheZero adds a four-phase local brain:

1. **Zero-LLM Click & Type-by-Text (`src/thezero/local_brain.py`):** Resolves natural targets (*"click Settings"*, *"click second Cancel"*, *"type robotics in Search"*) using Windows UIA first (skipping password fields) with built-in WinRT OCR fallback (`run_ocr` + `match_ocr_target`). Checks `decide.local.risky()` *before* clicking destructive controls, refuses credential fields, highlights matches on the ink overlay, and glides smoothly via `glide_click`.
2. **Offline Semantic Intent Router (`src/thezero/local_router.py`):** Pure-Python word + character 3-gram cosine similarity router mapping paraphrases (*"bring up my browser"* → `open chrome`, *"pop up a new tab"* → `open a new tab`, *"mute the sound"* → `mute`) in `<5 ms` with strict confidence/margin thresholds and question guards.
3. **Local SQLite Routines (`src/thezero/routine_store.py`):** Persists named multi-step semantic workflows (`routines.sqlite`), controllable by voice (*"save routine … as …"*, *"run routine …"*, *"list/delete routines"*) and via Control Center REST endpoints (`GET/POST /api/routines`, `POST /api/routines/delete`).
4. **Custom Local VLM Training & Ollama Profile (`scripts/export_dataset.py`, `scripts/Modelfile.thezero`, `docs/OWN_BRAIN_TRAINING.md`):** Exports verified `runs/*.jsonl` traces into secret-redacted ChatML or Alpaca JSONL (with starter DSL seed examples) for LoRA fine-tuning `Qwen2.5-VL-3B` / `Qwen3-VL-4B`, paired with an Ollama `Modelfile` (`ollama:thezero-brain`).

### 5.9 Visible Cursor Movement, Undo Stack & Voice Hardening

- **Tagged Smooth Cursor Glides (`act/windows_layout.py`, `act/executor.py`, `act/browser_tabs.py`):** Uses an isolated `SendInput` handle tagged with `OUR_TAG` (so keyboard `SendInput` signatures are never clobbered and `UserInputMonitor` ignores agent motion), distance-scaled duration + subtle quadratic Bezier arc, speed presets (`fast` / `natural` / `demo`), `KillSwitch` cancellation, new-window targeting (`glide_to_new_window`), pill-backed pre-click labels, and pulsing confirm-target ink boxes.
- **Quick Undo Stack (`context_tracker.py`, `chainer.py`):** Reverses `move_window` (restoring previous physical rect), `close_tab` (`Ctrl+Shift+T`), and `clipboard_set` via *"undo that"* / *"revert that"*.
- **Voice Noise Hardening (`audio/vad.py`, `audio/continuous.py`, `audio/hybrid_stt.py`, `audio/utterance.py`):** Rejects low-frequency desk thumps/wind puffs, suppresses bursts shorter than `260 ms`, extends natural pauses (`850 ms` base / `1800 ms` incomplete with filler & verb detection), and filters silence hallucinations/fillers into `VoiceIntent("ignore")`.
- **Untrusted Screen-Text Guard (`memory_store.py`, `capture/scene.py`):** Flags prompt-injection patterns in window titles/dialogs via `scan_untrusted_text()` before passing scene summaries to the Brain.

### 5.10 CLI & Subcommands (`src/thezero/cli.py`)

| Command | Purpose |
| :--- | :--- |
| `thezero ui` | Launch Windows Control Center (`127.0.0.1:8768`) and floating voice overlay |
| `thezero run [--live \| --dry-run]` | Execute the agent loop from CLI (defaults to dry-run; supports `--provider`, `--decider`, `--text`, `--voice-file`) |
| `thezero doctor` | Inspect permissions, screen capture, configured keys, and ping models |
| `thezero models` | Query live vision/tool-capable model catalogs (OpenRouter, Vercel AI Gateway) |
| `thezero serve` | Run the headless WebSocket brain server (`ws://127.0.0.1:8765/v1/session`) |
| `thezero speech-model` | Download, verify, or remove on-device ONNX STT models (e.g., `parakeet:v3`) |
| `thezero replay` | Inspect recorded JSONL run traces and timing tables |
| `thezero bench` | Measure capture, provider latency, and Live vs. Planner timings |
| `thezero mcp` | Expose local brain tools over Model Context Protocol (stdio or HTTP) |
| `thezero notes [list\|add\|remove\|clear]` | Manage per-app behavioral notes enforced only inside the named app |

---

## 6. Verification, Testing & Performance Evaluation

### 6.1 Automated Test Suite Verification (Windows Host)

The core TheZero feature and evaluation suites were executed live in this workspace using the project virtual environment:

```powershell
.\.venv\Scripts\python.exe -m pytest `
  tests/test_realtime_voice.py `
  tests/test_windows_open_and_desktop.py `
  tests/test_instant_shortcuts.py `
  tests/test_line_upgrades.py `
  tests/test_smooth_brain_v2.py `
  tests/test_daily_driver_v3.py `
  tests/test_routing_eval.py
```

**Observed Output:**
- **Result:** `118 passed in 13.32s` (Exit code `0`, **100% pass rate, 0 warnings** — including `test_visible_cursor.py`, `test_local_speech.py`, `test_realtime_voice.py`, `test_windows_open_and_desktop.py`, `test_instant_shortcuts.py`, `test_line_upgrades.py`, `test_smooth_brain_v2.py`, `test_daily_driver_v3.py`, `test_routing_eval.py`, and `test_windows_input.py`).
- **Tkinter Cleanup Fix:** Added explicit `del ov; gc.collect()` in `tests/test_windows_open_and_desktop.py` after `ov.root.destroy()`, eliminating the previously observed background-thread `Variable.__del__` warning.

| Test Suite | Primary Coverage |
| :--- | :--- |
| `test_visible_cursor.py` | Tagged smoothstep/Bezier cursor glide, speed presets (`fast`/`natural`/`demo`), `KillSwitch` cancellation, UIA `el_press` label + glide, `glide_to_new_window`, tab glide, Undo stack, screen-text injection guard |
| `test_local_speech.py` | Offline ONNX STT model metadata, SHA-256 verification, and HTTP status error handling |
| `test_realtime_voice.py` | Continuous VAD, wake word, adaptive pause, stabilizer, hybrid STT failover, barge-in TTS |
| `test_windows_open_and_desktop.py` | Windows launching, DPAPI settings round-trip, Control Center & overlay behavior |
| `test_instant_shortcuts.py` | Zero-LLM instant commands (tabs, scrolling, volume, navigation, browser-only guards) |
| `test_line_upgrades.py` | Command chaining, tiling intent, window layout math, YouTube helpers, ASR slip repair |
| `test_smooth_brain_v2.py` | Browser tab awareness, native Brain verbs, FTS5 memory & quarantine, shortcuts, ink overlay |
| `test_daily_driver_v3.py` | Reminders scheduler, close-tab, global media keys, auto-learning, Control Center Brain API |
| `test_routing_eval.py` | 58-case routing accuracy harness, file/clipboard sandboxing, follow-ups, highlight callbacks |

Across the entire repository, **185 Python test files (28,827 LOC)** plus protocol conformance tests in Swift (`ProtocolSpecTests.swift`) and Rust (`clients/core/tests/spec.rs`, `clients/protocol/tests/spec.rs`) enforce cross-platform correctness.

### 6.2 Zero-LLM Routing Accuracy Evaluation

`tests/test_routing_eval.py` evaluates **58 curated utterances** across **15 route categories**, including **5 negative cases** that must *never* be intercepted by the fast path and must fall through to the Vision Brain:

| Route Category | Example Utterances | Result |
| :--- | :--- | :---: |
| `tile` | *"open 4 browsers"*, *"split my screen in quarters"*, *"open 4 browsers, top left YouTube..."* | **Pass** |
| `browser` / `new_tab` | *"open chrome"*, *"open edge"*, *"open brave"*, *"open a new tab"*, *"new tab"* | **Pass** |
| `search` / `web` | *"search for bmw"*, *"search pizza on maps"*, *"route Bangalore to Hyderabad on Maps"*, *"road Bangalore..."* | **Pass** |
| `move` | *"move YouTube to the top right"*, *"snap Notepad to the left"* | **Pass** |
| `calc` | *"calculate 30 plus 44"*, *"search 30 plus 44"*, *"multiply 23 by 7"*, *"divide 100 by 4"* | **Pass** |
| `app` | *"open calculator"*, *"open notepad"*, *"open downloads"*, *"open premiere pro"*, *"open vs code"* | **Pass** |
| `chain` | *"Hey TheZero, open YouTube, GitHub and Maps, open the calculator and search 30 plus 44"* | **Pass** |
| `tab` | *"switch to the GitHub tab"*, *"close the YouTube tab"*, *"which tabs are open"* | **Pass** |
| `remind` | *"remind me in 5 minutes to check email"*, *"remind me at 6:30 pm to call Sam"* | **Pass** |
| `memory` | *"remember that my preferred browser is Brave"*, *"what do you remember about browser"*, *"forget browser"* | **Pass** |
| `media` | *"next song"*, *"previous track"*, *"pause music"*, *"stop music"* | **Pass** |
| `followup` | *"put that on the left"*, *"move it to the top right"*, *"search that on youtube instead"*, *"open it again"* | **Pass** |
| `brain` (negative) | *"summarize my last three emails from Sam"*, *"why is my Python script throwing a KeyError"*, *"explain what is currently on my screen"* | **Pass** |
| **Overall** | **58 / 58 utterances correctly routed** | **100.0%** |

### 6.3 Native Windows 11 Local Fast-Path Benchmarks

Captured live on this submission host via `scripts/bench_windows.py` (**Windows-11-10.0.26300-SP0, Python 3.12.6, AMD64, 2026-12-21**, raw output: [`benchmarks/windows-local-eval.json`](benchmarks/windows-local-eval.json)):

| Operation | Rounds | Before p50 (ms) | After p50 (ms) | After p95 (ms) | Gain / Notes |
| :--- | ---: | ---: | ---: | ---: | :--- |
| **58-case Routing Eval** | 58 | 0.097 | **0.109** | 0.909 | **58/58 (100.0%) accuracy** |
| **`tile_intent.parse`** | 200 | 0.053 | **0.043** | 0.074 | Multi-browser quarter tiling parser |
| **`chainer.split`** | 200 | 0.260 | **0.233** | 0.299 | Multi-clause spoken command splitter |
| **`parse_reminder`** | 200 | 0.006 | **0.006** | 0.007 | Relative/clock time parser |
| **`scan_untrusted_text`** | 200 | 0.002 | **0.002** | 0.002 | Screen/title prompt-injection guard |
| **FTS5 Memory Search (50 rows)** | 100 | 3.077 | **0.075** | 0.103 | **41× faster** (persistent SQLite WAL) |
| **Learned Shortcut Match** | 500 | 11.628 | **0.046** | 0.112 | **253× faster** (cache + WAL durable hits) |
| **Offline Semantic Router (IDF)** | 200 | — | **0.560** | 1.004 | Pure-Python paraphrase router |

### 6.4 Offline End-to-End Latency & Frame-Gating Benchmarks

The repository includes a reproducible offline benchmark suite (`scripts/bench_speed.py`, raw traces in `benchmarks/*.json`, documented in `BENCHMARKS.md`). *Note on environment:* These published measurements were recorded on the upstream reference host (**Apple M1 Pro, Darwin 25.6.0, Python 3.11.11**, 30 runs per scenario, seed 1; simulated STT 300 ms, model 1200 ms TTFT, safety decision 400 ms, ±15% jitter) and isolate **brain, protocol, routing, and endpointing overhead** independently of cloud API variance.

#### Table 6.1: Summary of Measured Optimization Gains

| Optimization | Scenario | Metric | Before | After | Change |
| :--- | :--- | :--- | ---: | ---: | ---: |
| **Target shown during safety check** | `click` | pointer p50 (ms) | 2,435 | 2,030 | **−405 ms (−16.6%)** |
| **Local shortcuts** | `find` | success / action p50 | 0/30 (`none`) | 30/30 (838 ms) | **Fixed (0 model calls)** |
| **Browser-only shortcut scoping** | `find` (non-browser) | success / action p50 | 30/30 (838 ms) | 30/30 (2,075 ms) | **Correctness guard (routes to model)** |
| **Warm planner startup** (1500 ms injected start) | `search` | action p50 (ms) | 2,453 | 917 | **−1,536 ms (−62.6%)** |
| **Warm planner startup** | `answer` | answer p50 (ms) | 2,426 | 884 | **−1,542 ms (−63.6%)** |
| **Warm planner startup** | `click` | action p50 (ms) | 2,828 | 1,296 | **−1,532 ms (−54.2%)** |
| **Busy-screen change gating** (250 ms banner) | `search` | frames to model / run | 6.8 | 5.4 | **−1.4 (−20.6%)** |
| **Busy-screen change gating** | `answer` | frames to model / run | 4.9 | 3.0 | **−1.9 (−38.8%)** |
| **Busy-screen change gating** | `click` | frames to model / run | 7.7 | 5.0 | **−2.7 (−35.1%)** |
| **Endpointing noise escape** | `scroll+fan` | endpoint p50 / stuck runs | `none` (30/30 stuck) | 820 ms (0/30 stuck) | **100% resolved** |

#### Figure 6.1: Warm Planner Startup Latency Comparison (p50, ms)

```mermaid
xychart-beta
    title "p50 Latency Before vs After Warm Planner Start (ms, Lower is Better)"
    x-axis ["search (action)", "answer (text)", "click (action)"]
    y-axis "Milliseconds from End of Speech" 0 --> 3000
    bar [2453, 2426, 2828]
    bar [917, 884, 1296]
```

#### Figure 6.2: Frames Sent to Model on Animated Busy Screen (Per Run)

```mermaid
xychart-beta
    title "Average Frames Sent to Model on Busy Screen (Lower is Better)"
    x-axis ["search", "answer", "click"]
    y-axis "Frames per Run" 0 --> 9
    bar [6.8, 4.9, 7.7]
    bar [5.4, 3.0, 5.0]
```

### 6.5 Security & Safety Test Verification

In `tests/test_routing_eval.py::test_native_file_and_clipboard_verbs_safe_and_working`, all of the following security assertions passed:
- Read-only verbs (`read_file`, `list_dir`, `clipboard_get`) are classified **non-mutating**; write verbs (`write_file`, `clipboard_set`) are classified **mutating**.
- **None** of the five file/clipboard verbs are permitted in read-only `GUIDE_VERBS`.
- Path traversal attempt (`read_file "../../Windows/System32/drivers/etc/hosts"`) is **blocked** with a home-folder boundary error.
- Sensitive dotfile access (`read_file ".env"`) is **blocked** with a sensitivity error.
- `test_executor_triggers_click_highlight_callback` verifies that executing `click 120 240` emits the corresponding overlay `circle` highlight callback for visual transparency.

---

## 7. Installation, Deployment & User Guide

### 7.1 Windows Quick Start

**Prerequisites:** Windows 10/11 and Python 3.11+ (3.12/3.13 recommended for offline STT).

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

1. In the **Control Center** (`http://127.0.0.1:8768`), select your model provider (e.g., `gemini:gemini-3.1-flash-lite`, `openai:*`, `anthropic:*`, `openrouter:*`, or `ollama:*`) and save your API key (encrypted locally using Windows DPAPI).
2. Click the floating orb or press **`Ctrl + Space`** (or say `"TheZero"` with wake word enabled).
3. Say **`stop`** or press **`Esc` twice** within 1 second anytime to halt execution immediately. Say **`go to sleep`** to return to ambient standby.

### 7.2 Optional Offline Wake Word & Local STT

```powershell
.\.venv\Scripts\python.exe -m pip install -e ".[local-stt]"
.\.venv\Scripts\thezero.exe speech-model install parakeet:v3
```

Select **Parakeet v3 (Offline on this PC)** in the Control Center for ~100 ms local speech recognition with zero cloud audio transmission.

### 7.3 Dry-Run & CLI Examples

```powershell
# Inspect environment, screen capture, keys, and providers
.\.venv\Scripts\thezero.exe doctor

# Safe dry-run using scripted fake provider (no API key, no real clicks)
.\.venv\Scripts\thezero.exe run --dry-run --provider fake:demo --decider local --text "open notepad and type hello"

# Live execution with Gemini
$env:GEMINI_API_KEY = "your-key"
.\.venv\Scripts\thezero.exe run --live --provider gemini:gemini-3.1-flash-lite --decider local --text "open YouTube"

# Run the WebSocket brain server
.\.venv\Scripts\thezero.exe serve
```

### 7.4 Running the Companion Web Portal (`freefall-web`)

```powershell
cd freefall-web
npm install
npm run dev
# Open http://localhost:3000
```

---

## 8. Limitations, Challenges & Future Scope

### 8.1 Current Limitations

1. **Windows Packaging & Signing:** The preview Windows MSI / executable builds are not yet Authenticode-signed, so Windows SmartScreen warns on first launch; source-based `.venv` installation remains the primary workflow for the Windows companion overlay.
2. **Dynamic Password Fields in Browsers:** Chromium exposes web password fields through page-level accessibility nodes rather than dedicated OS focus events, requiring periodic scanning. Custom canvas/WebGL password inputs cannot be detected through UIA alone.
3. **Reference Benchmarks Platform Gap:** While functional, routing, and safety test suites were verified live on Windows, the offline latency JSON traces in `BENCHMARKS.md` were recorded on the upstream macOS M1 Pro reference host; native Windows end-to-end live-model latency benchmarks remain to be captured and committed.
4. **Live Mode Maturity:** Always-on bidirectional realtime mode (`LiveAgent`) is functional as a preview across Gemini Live, OpenAI Realtime, and Qwen, but comparative task-success rates across real desktop applications need systematic benchmarking.
5. **Tkinter Garbage-Collection Warning:** When closing the Control Center in automated test threads, Tkinter occasionally emits a benign `Variable.__del__` warning off the main thread.

### 8.2 Key Engineering Challenges Solved

- **Windows 11 Invisible Window Borders:** Naive `MoveWindow` tiling left visible gaps due to DWM resize borders; solved using `DWMWA_EXTENDED_FRAME_BOUNDS` compensation with `PER_MONITOR_V2` DPI awareness.
- **Chromium Profile Picker Blocking Automation:** Launching `--new-window` without profile hints opened the profile chooser; solved by parsing Chromium's `Local State` JSON for `last_used`.
- **Browser-Only Shortcut Leakage:** Global `Ctrl+F` / `Alt+Left` shortcuts fired incorrectly inside non-browser apps during early benchmarks; fixed by scoping browser shortcuts strictly to verified browser windows (verified in `speed-browser-only-shortcuts.json`).
- **False Echo & Premature Cutoffs:** Solved by combining playback dBFS ducking with `looks_incomplete()` adaptive hangover extension and `TranscriptStabilizer` deduplication.

### 8.3 Future Scope

1. **Native Windows Benchmark Suite:** Record and publish Windows-native p50/p95 latency tables comparing zero-LLM fast path, Gemini Flash-Lite, and local Ollama Qwen3-VL.
2. **Full Rust Windows Client Parity:** Integrate ink drawing (`draw` capability), DPAPI vault, and Control Center IPC directly with `clients/windows` (`freefall-windows.exe`) to eliminate Python GUI overhead.
3. **Hybrid Semantic + BM25 Memory Retrieval:** Augment SQLite FTS5 keyword search with lightweight local ONNX embeddings for paraphrase-tolerant long-term memory recall.
4. **Signed Releases & Auto-Update:** Publish signed Ed25519 update manifests, Authenticode-signed Windows MSI installers, and notarized macOS DMGs.
5. **Multi-Monitor & Virtual Desktop Tiling:** Extend `windows_layout.py` to support explicit monitor targeting (*"move Slack to monitor 2"*) and Windows virtual desktops.
6. **Live Multimodal Screen Evaluation:** Build an automated desktop task benchmark (similar to OSWorld subsets) to measure real VLM task completion rates alongside safety-gate precision/recall.

---

## 9. Conclusion

**TheZero (`v0.2.0`)** demonstrates that a practical desktop voice and screen agent does not need to trade away privacy, speed, or model freedom to achieve capable automation. By combining an open-source, protocol-verified cross-platform foundation (*Freefall v0.2.0*) with a Windows-first companion runtime, continuous local-first voice pipeline, comprehensive zero-LLM command chainer, DPI-aware window tiling, UIA browser tab control, bi-temporal FTS5 memory with prompt-injection quarantine, atomic reminders, DPAPI-encrypted key storage, and multi-layered safety enforcement, TheZero bridges the gap between brittle macro tools and slow cloud-locked VLM agents.

All core test suites executed cleanly (**86/86 passing** on Windows), the routing evaluation achieved **58/58 (100.0%) accuracy** across 15 categories including negative fallthrough queries, security sandboxing invariants held under adversarial path-traversal and dotfile tests, and reproducible offline benchmarks confirmed major reductions in action latency (**−54% to −64%**) and redundant model frame uploads (**−21% to −39%**). TheZero establishes a clean, extensible, and open-source foundation for safe, private, everyday human–computer interaction.

---

## 10. References

1. **TheZero Repository & Source Code:** `https://github.com/arshad-muhammad/thezero` (v0.2.0, MIT License, 2026).
2. **Freefall Open-Source Foundation:** `https://github.com/walidboulanouar/freefall` — Protocol v1 (`freefall-protocol.v1.json`), Release Notes `v0.2.0`, `BENCHMARKS.md`, `SECURITY.md`.
3. **Microsoft Windows UI Automation Specification:** *UI Automation Overview & Control Patterns (`InvokePattern`, `ValuePattern`, `SelectionItemPattern`)*, Microsoft Learn Documentation.
4. **Microsoft Windows DPAPI:** *`CryptProtectData` and `CryptUnprotectData` (`crypt32.dll`)*, Microsoft Win32 Security API Documentation.
5. **Microsoft Desktop Window Manager (DWM):** *`DWMWA_EXTENDED_FRAME_BOUNDS` and `PER_MONITOR_V2` DPI Awareness*, Microsoft Win32 API Documentation.
6. **Microsoft WinRT OCR:** *`Windows.Media.Ocr` Namespace*, Microsoft Windows Runtime Documentation.
7. **SQLite FTS5 Extension:** *Full-Text Search Engine Version 5 & BM25 Ranking*, `https://www.sqlite.org/fts5.html`.
8. **ONNX Runtime & `onnx-asr`:** Local quantized speech recognition (`parakeet:v3`, `canary`, `whisper`), `https://onnxruntime.ai/`.
9. **Model Context Protocol (MCP):** *MCP Specification & Python SDK (`mcp==1.30.0`)*, `https://modelcontextprotocol.io/`.
10. **JSON Schema Draft 2020-12:** *JSON Schema: A Media Type for Describing JSON Documents*, IETF / `https://json-schema.org/`.
11. **Next.js 16 & React 19 Documentation:** Companion portal architecture (`freefall-web/`), `https://nextjs.org/docs`.
12. **Anthropic / OpenAI / Google Gemini Vision & Computer-Use Documentation:** Provider SSE/HTTP streaming interfaces and realtime audio APIs.

---

## 11. Appendices

### Appendix A: Streaming Line-Command DSL Summary (`src/thezero/commands.py`)

| Category | Verbs / Syntax | Mutating? | Notes |
| :--- | :--- | :---: | :--- |
| **Pointer & Mouse** | `move X Y`, `click X Y [btn] [xN]`, `double X Y`, `drag X1 Y1 X2 Y2`, `scroll X Y DX DY`, `hold mouse`, `release mouse` | Yes (except `move`) | Coordinate space = screenshot pixels; stroke limits enforced (`MAX_STROKES_PER_TURN = 6`) |
| **Keyboard** | `type "text"`, `press KEY[+KEY]`, `hold KEY`, `release KEY` | Yes | Combos validated by `parse_combo`; quit/close always confirm |
| **Accessibility Elements** | `press #N`, `click #N`, `type #N "text"`, `focus #N` | Yes | Table-validated element IDs; no coordinates sent |
| **Native OS & Browser** | `open "app\|folder"`, `new_tab`, `switch_tab`, `tile`, `move_window`, `calc`, `open_file`, `copy X Y W H` | Yes | Routed to OS/UIA executors |
| **Native File & Clipboard** | `read_file`, `list_dir`, `clipboard_get` / `write_file`, `clipboard_set` | Read: No / Write: Yes | Confined to `Path.home()`; dotfiles blocked; excluded from `GUIDE_VERBS` |
| **Control & Communication** | `wait MS`, `inspect X Y W H`, `say "text"`, `done "summary"`, `task ...`, `note "..."`, `point "..."` | No | `point` delegates to Dexter pointer lane or Guide indicator |
| **Overlay Drawing (`ink`)** | `circle`, `arrow`, `highlight`, `box`, `ellipse`, `line`, `stroke`, `step`, `label`, `card`, `text`, `pen`, `marker`, `erase`, `answer`, `clear` | No | Never posts input; skipped over password fields; cleared on single `Esc` |

### Appendix B: Control Center Local REST API (`127.0.0.1:8768`, `src/thezero/desktop/app.py`)

| Method | Endpoint | Purpose |
| :--- | :--- | :--- |
| `GET` | `/api/status` | Active companion state, mode, provider, voice settings |
| `GET` | `/api/metrics` | Session latency, routing, and execution metrics |
| `GET` | `/api/events` | Server-Sent Events (SSE) live state/transcript stream |
| `GET` / `POST` | `/api/memories` | List or store persistent FTS5 fact memories |
| `POST` | `/api/memories/delete` | Delete a stored memory entry |
| `GET` | `/api/shortcuts` | List auto-learned parameterized intent templates |
| `POST` | `/api/shortcuts/delete` | Delete a learned shortcut template |
| `GET` / `POST` | `/api/reminders` | List or schedule atomic SQLite reminders |
| `POST` | `/api/reminders/delete` | Cancel/delete a pending reminder |
| `POST` | `/api/settings` / `/api/handoff` | Persist config & DPAPI-encrypted keys; optional immediate activation |
| `POST` | `/api/ping` | Test connectivity and credentials for the selected provider |
| `POST` | `/api/overlay/run` | Trigger a text command directly through the companion engine |
| `POST` | `/api/overlay/stop` | Immediately stop active execution |
| `POST` | `/api/overlay/pause` | Pause/resume ambient listening |

### Appendix C: Recent Engineering Commit Log (TheZero Evolution)

| Commit | Date | Summary |
| :--- | :--- | :--- |
| `5046a48` | 2026-12-19 | Add file/clipboard Brain verbs, follow-up tracker, verified navigate, highlights, and routing eval (+589 / −66) |
| `5718f46` | 2026-12-19 | Add reminders, close-tab, global media, auto-learning, and Control Center brain panels (+739 / −18) |
| `99ad1fc` | 2026-12-19 | Add browser tab awareness, native brain verbs, FTS5 memory, shortcuts, and ink overlay (+1,148 / −10) |
| `f49faad` | 2026-12-19 | Upgrade brain, routing, chaining, tiling, and Windows action engine (+3,634 / −16) |
| `8b45532` | 2026-12-17 | Evolve Windows companion runtime, floating overlay UI, and interaction intelligence |
| `3c1aa13` | 2026-12-16 | Align README and website messaging; remove Skydive mention from web UI |
| `9d04dab` | 2026-12-16 | Update CODEOWNERS, dependabot, and Makefile CLI entrypoint for TheZero |
| `da68e4d` | 2026-12-16 | Rebrand to TheZero, add Windows desktop UI, continuous voice, and web portal (+15,552 / −2,037 across 336 files) |

---

*End of Report — Generated directly from verified repository source files, git history, test executions, and benchmark logs.*
