"""Local Control Center web server + Edge app window + floating overlay coordinator."""

from __future__ import annotations

import asyncio
import json
import os
import queue
import shutil
import subprocess
import sys
import threading
import webbrowser
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from ..config import load_config, split_spec
from .overlay import FloatingOverlay
from .secrets import apply_keys_to_env, load_keys, load_settings, save_key, save_settings

CONTROL_HOST = "127.0.0.1"
CONTROL_PORT = 8768

_EDGE_PATHS = [
    Path(os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)"))
    / "Microsoft"
    / "Edge"
    / "Application"
    / "msedge.exe",
    Path(os.environ.get("ProgramFiles", r"C:\Program Files")) / "Microsoft" / "Edge" / "Application" / "msedge.exe",
]


def _open_app_window(url: str) -> None:
    for edge in _EDGE_PATHS:
        if edge.is_file():
            subprocess.Popen([str(edge), f"--app={url}", "--window-size=920,740"], close_fds=True)
            return
    chrome = shutil.which("chrome.exe") or shutil.which("chrome")
    if chrome:
        subprocess.Popen([chrome, f"--app={url}", "--window-size=920,740"], close_fds=True)
        return
    webbrowser.open(url)


_DASHBOARD_HTML = """<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width,initial-scale=1" />
  <title>thezero Desktop — Setup &amp; Voice Control</title>
  <link rel="icon" href="/assets/logo-bg.png" />
  <style>
    :root {
      --ink: #0B1221;
      --ink-2: #475569;
      --accent: #007BFF;
      --accent-deep: #005CE6;
      --border: #E2E8F0;
      --surface: #FFFFFF;
      --bg: #F4F8FF;
    }
    * { box-sizing: border-box; }
    body {
      margin: 0;
      font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Inter, sans-serif;
      background: var(--bg);
      color: var(--ink);
    }
    .hero {
      background: linear-gradient(135deg, #DCEBFF 0%, #EFF6FF 55%, #D6E7FF 100%);
      padding: 28px 24px 36px;
      border-bottom: 1px solid rgba(15, 23, 42, 0.08);
    }
    .wrap { max-width: 820px; margin: 0 auto; }
    .brand { display: flex; align-items: center; justify-content: space-between; gap: 12px; }
    .brand-left { display: flex; align-items: center; gap: 10px; font-weight: 800; font-size: 20px; letter-spacing: -0.02em; }
    .badge {
      display: inline-flex; align-items: center; gap: 6px;
      background: rgba(255,255,255,0.85); border: 1px solid rgba(255,255,255,0.9);
      padding: 5px 12px; border-radius: 999px; font-size: 12px; font-weight: 600;
    }
    .dot { width: 8px; height: 8px; border-radius: 50%; background: #1FA971; }
    .hero h1 { margin: 16px 0 6px; font-size: 30px; letter-spacing: -0.03em; }
    .hero p { margin: 0; color: rgba(11,18,33,0.78); font-size: 14.5px; }
    .main { padding: 24px; margin-top: -18px; }
    .grid { display: grid; grid-template-columns: 1fr 1fr; gap: 16px; }
    @media (max-width: 720px) { .grid { grid-template-columns: 1fr; } }
    .card {
      background: var(--surface); border: 1px solid var(--border);
      border-radius: 20px; padding: 20px;
      box-shadow: 0 12px 36px -18px rgba(15, 23, 42, 0.14);
    }
    .card h2 { margin: 0 0 4px; font-size: 15px; }
    .sub { margin: 0 0 14px; font-size: 12.5px; color: var(--ink-2); }
    label { display: block; font-size: 12px; font-weight: 600; margin: 10px 0 5px; color: #334155; }
    select, input {
      width: 100%; padding: 9px 11px; border-radius: 10px; border: 1px solid #CBD5E1;
      font-size: 13px; background: #FFF; color: var(--ink);
    }
    input:focus, select:focus { outline: 2px solid rgba(255,90,54,0.28); border-color: var(--accent); }
    .row { display: flex; gap: 8px; align-items: center; margin-top: 12px; flex-wrap: wrap; }
    .btn {
      border: 0; border-radius: 999px; padding: 9px 16px; font-size: 12.5px;
      font-weight: 700; cursor: pointer; display: inline-flex; align-items: center; gap: 6px;
    }
    .btn-primary { background: var(--ink); color: #FFF; }
    .btn-primary:hover { background: #162038; }
    .btn-coral { background: var(--accent); color: #FFF; }
    .btn-coral:hover { background: var(--accent-deep); }
    .btn-ghost { background: #F1F5F9; color: var(--ink); }
    .status-box {
      margin-top: 12px; padding: 10px 12px; border-radius: 10px;
      background: #F8FAFC; border: 1px solid var(--border); font-size: 12px; color: #334155;
    }
    .full { grid-column: 1 / -1; display: flex; align-items: center; justify-content: space-between; gap: 16px; flex-wrap: wrap; }
  </style>
</head>
<body>
  <section class="hero">
    <div class="wrap">
      <div class="brand">
        <div class="brand-left">
          <img src="/assets/logo-transparent.png" alt="thezero" width="32" height="32" style="object-fit:contain;" />
          <span>thezero Desktop</span>
        </div>
        <div class="badge"><span class="dot"></span><span id="overlayStatus">Overlay Active</span></div>
      </div>
      <h1>Talk, it clicks.</h1>
      <p>Keys stay encrypted on this PC with Windows DPAPI. Click the floating orb anytime to speak.</p>
    </div>
  </section>

  <main class="main">
    <div class="wrap grid">
      <div class="card">
        <h2>1. Model &amp; Provider</h2>
        <p class="sub">Pick any cloud or local model. Saved immediately.</p>
        <label for="vendor">Provider</label>
        <select id="vendor" onchange="syncDefaults()">
          <option value="local">Local Offline (Zero Setup, No API Key)</option>
          <option value="ollama">Ollama (Local Vision Model)</option>
          <option value="gemini">Google Gemini</option>
          <option value="openai">OpenAI</option>
          <option value="anthropic">Anthropic Claude</option>
          <option value="openrouter">OpenRouter</option>
          <option value="deepseek">DeepSeek</option>
        </select>
        <label for="model">Model ID</label>
        <input id="model" value="offline" />
        <label for="apiKey">API Key (DPAPI-encrypted locally)</label>
        <input id="apiKey" type="password" placeholder="Paste key (leave blank to keep saved)" />
        <div class="row">
          <button class="btn btn-primary" onclick="saveConfig()">Save &amp; Connect</button>
          <button class="btn btn-ghost" onclick="pingKey()">Test Key</button>
        </div>
        <div class="status-box" id="keyStatus">Loading saved setup...</div>
      </div>

      <div class="card">
        <h2>2. Voice &amp; Safety Mode</h2>
        <p class="sub">Choose how TheZero hears you and executes actions.</p>
        <label for="stt">Speech-to-Text</label>
        <select id="stt">
          <option value="sapi:local">Built-in Windows Offline Speech (0 MB, Zero Setup)</option>
          <option value="tinyasr:en-es-it-pt">TinyASR (EN/ES/IT/PT · 47 MB Offline INT4)</option>
          <option value="tinyasr:en-ru-uk">TinyASR (EN/RU/UK · 48 MB Offline INT4)</option>
          <option value="tinyasr:fr-de">TinyASR (FR/DE · 47 MB Offline INT4)</option>
          <option value="whisper-local">Whisper Local (127.0.0.1:8178)</option>
          <option value="gemini:gemini-3.1-flash-lite">Gemini STT (uses Gemini key)</option>
          <option value="openai:gpt-4o-mini-transcribe">OpenAI Transcribe (uses OpenAI key)</option>
        </select>
        <label for="voiceMode">Listening Mode</label>
        <select id="voiceMode">
          <option value="continuous">Continuous (Ambient wake-word &amp; hands-free)</option>
          <option value="manual">Manual (Click orb to start/stop)</option>
        </select>
        <div style="display:grid; grid-template-columns:1fr 1fr; gap:10px;">
          <div>
            <label for="wakeWord">Wake Word ("TheZero")</label>
            <select id="wakeWord">
              <option value="true">Enabled (local VAD + wake)</option>
              <option value="false">Hotkey / click only</option>
            </select>
          </div>
          <div>
            <label for="hotkey">Global Activation Hotkey</label>
            <select id="hotkey">
              <option value="ctrl+space">Ctrl + Space</option>
              <option value="ctrl+shift+space">Ctrl + Shift + Space</option>
              <option value="alt+space">Alt + Space</option>
              <option value="f9">F9</option>
              <option value="">Disabled</option>
            </select>
          </div>
        </div>
        <div style="display:grid; grid-template-columns:1fr 1fr; gap:10px;">
          <div>
            <label for="allowCloudStt">Voice Privacy &amp; Cloud STT</label>
            <select id="allowCloudStt">
              <option value="true">Active sessions only (ambient stays local)</option>
              <option value="false">Local STT only (never send audio)</option>
            </select>
          </div>
          <div>
            <label for="speakReplies">Spoken Voice Replies</label>
            <select id="speakReplies">
              <option value="false">Muted (text &amp; orb status only)</option>
              <option value="true">Speak answers (barge-in supported)</option>
            </select>
          </div>
        </div>
        <label for="mode">Execution Mode</label>
        <select id="mode">
          <option value="live">Live (Real mouse, keyboard &amp; open)</option>
          <option value="dry-run">Dry-run (Preview only, clicks nothing)</option>
        </select>
        <label for="decider">Safety Checker</label>
        <select id="decider">
          <option value="local">Local fast checker (offline)</option>
          <option value="structured">Same model (structured JSON)</option>
        </select>
        <label for="companionMode">Companion Architecture</label>
        <select id="companionMode">
          <option value="standard">Standard (Local instant + turn-based Vision Brain)</option>
          <option value="live">Live Companion (Skydive-style streaming audio + vision)</option>
        </select>
        <label for="liveProvider">Live Companion Model (when Live Companion is active)</label>
        <input id="liveProvider" value="gemini-live:gemini-4-live" />
        <label for="confirmations">Confirmations</label>
        <select id="confirmations">
          <option value="false">Auto-run Return &amp; clicks (hard deny &amp; Close still ask)</option>
          <option value="true">Ask before every Return / Send / Delete</option>
        </select>
        <label for="visibleCursor">Cursor Movement</label>
        <select id="visibleCursor">
          <option value="true">On — smoothly glide cursor to clicks, selections &amp; opened windows</option>
          <option value="false">Off — instant actions without cursor animation</option>
        </select>
        <label for="cursorSpeed">Cursor Speed</label>
        <select id="cursorSpeed">
          <option value="fast">Fast (snappy daily driving)</option>
          <option value="natural">Natural (distance-scaled smooth arc)</option>
          <option value="demo">Demo / Slow (easy to follow on screen)</option>
        </select>
        <div class="row">
          <button class="btn btn-ghost" onclick="saveConfig()">Apply Mode</button>
        </div>
      </div>

      <div class="card full">
        <div>
          <h2>3. Floating Overlay &amp; Quick Task</h2>
          <p class="sub" style="margin:0;">The floating orb stays on top across Chrome, Notepad, and all apps. Press <b>Esc twice</b> anytime to stop.</p>
        </div>
        <div class="row" style="margin:0;">
          <input id="quickTask" style="width:260px;" placeholder='e.g. open Chrome, YouTube, Instagram' />
          <button class="btn btn-coral" onclick="runQuickTask()">Run Now</button>
        </div>
      </div>

      <div class="card">
        <h2>4. Brain Latency &amp; Routing</h2>
        <div id="metricsBox" class="status" style="margin-top:8px; line-height:1.7;">Loading metrics...</div>
      </div>

      <div class="card">
        <h2>5. Memories (FTS5)</h2>
        <div class="row" style="margin-top:0;">
          <input id="memInput" placeholder="e.g. My preferred browser is Chrome" />
          <button class="btn btn-ghost" onclick="addMemory()">Save</button>
        </div>
        <div id="memList" class="status" style="margin-top:10px;"></div>
      </div>

      <div class="card">
        <h2>6. Learned Shortcuts</h2>
        <div id="shortcutList" class="status" style="margin-top:8px;">No learned shortcuts yet.</div>
      </div>

      <div class="card">
        <h2>7. Reminders</h2>
        <div class="row" style="margin-top:0;">
          <input id="remInput" placeholder="e.g. remind me in 5 minutes to stretch" />
          <button class="btn btn-ghost" onclick="addReminder()">Add</button>
        </div>
        <div id="remList" class="status" style="margin-top:10px;"></div>
      </div>
    </div>
  </main>

  <script>
    const MODEL_DEFAULTS = {
      local: "offline",
      ollama: "thezero-brain",
      gemini: "gemini-3.1-flash-lite",
      openai: "gpt-6-luna",
      anthropic: "claude-haiku-5-5",
      openrouter: "google/gemini-3.1-flash-lite",
      deepseek: "deepseek-flash",
    };

    function syncDefaults() {
      const v = document.getElementById("vendor").value;
      document.getElementById("model").value = MODEL_DEFAULTS[v] || "";
    }

    async function refresh() {
      const r = await fetch("/api/status");
      const data = await r.json();
      const [v, m] = (data.settings.provider || "local:offline").split(":", 2);
      document.getElementById("vendor").value = v || "local";
      document.getElementById("model").value = m || MODEL_DEFAULTS[v] || "";
      document.getElementById("stt").value = data.settings.stt || "sapi:local";
      document.getElementById("voiceMode").value = data.settings.voice_mode || "continuous";
      document.getElementById("wakeWord").value = String(data.settings.wake_word !== false);
      document.getElementById("hotkey").value = data.settings.hotkey ?? "ctrl+space";
      document.getElementById("allowCloudStt").value = String(data.settings.allow_cloud_stt !== false);
      document.getElementById("speakReplies").value = String(data.settings.speak_replies === true);
      document.getElementById("mode").value = data.settings.mode || "live";
      document.getElementById("decider").value = (data.settings.decider || "").startsWith("structured:") ? "structured" : "local";
      document.getElementById("companionMode").value = data.settings.companion_mode || "standard";
      document.getElementById("liveProvider").value = data.settings.live_provider || "gemini-live:gemini-4-live";
      document.getElementById("confirmations").value = String(data.settings.confirmations === true);
      document.getElementById("visibleCursor").value = String(data.settings.visible_cursor !== false);
      document.getElementById("cursorSpeed").value = data.settings.cursor_speed || "natural";
      const saved = data.saved_vendors.length ? "Saved keys: " + data.saved_vendors.join(", ") : "100% Local Offline — no API key required.";
      document.getElementById("keyStatus").textContent = (v === "local" ? "100% Local Offline — zero API keys or external servers needed." : saved) + (data.settings.account_email ? " · Account: " + data.settings.account_email : "");
      refreshBrainPanels();
    }

    function esc(s) {
      return String(s || "").replace(/[&<>"']/g, c => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
    }

    async function refreshBrainPanels() {
      try {
        const [mRes, memRes, scRes, rRes] = await Promise.all([
          fetch("/api/metrics"),
          fetch("/api/memories"),
          fetch("/api/shortcuts"),
          fetch("/api/reminders"),
        ]);
        const metrics = await mRes.json();
        const m = metrics.metrics || {};
        document.getElementById("metricsBox").innerHTML =
          "Fast-path: <b>" + (m.fast_count || 0) + "</b> (avg " + (m.fast_avg_ms || 0) + " ms)<br/>" +
          "Vision Brain: <b>" + (m.brain_count || 0) + "</b> (avg " + (m.brain_avg_ms || 0) + " ms)<br/>" +
          "Compound splits: <b>" + (m.compound_count || 0) + "</b> · Shortcuts: <b>" + (m.shortcut_templates || 0) + "</b> (" + (m.shortcut_hits || 0) + " hits)<br/>" +
          "Memories: <b>" + (m.memories_count || 0) + "</b> · Pending reminders: <b>" + (m.reminders_pending || 0) + "</b><br/>" +
          "Last route: <b>" + esc(m.last_route || "idle") + "</b> (" + (m.last_ms || 0) + " ms)";

        const mems = (await memRes.json()).memories || [];
        document.getElementById("memList").innerHTML = mems.length
          ? mems.map(x => `<div style="display:flex;justify-content:space-between;gap:8px;margin-bottom:6px;"><span>${esc(x.content)}</span><button class="btn btn-ghost" style="padding:3px 8px;font-size:11px;" onclick="delMemory('${esc(x.id)}')">Forget</button></div>`).join("")
          : "No saved memories yet.";

        const scs = (await scRes.json()).shortcuts || [];
        document.getElementById("shortcutList").innerHTML = scs.length
          ? scs.map(x => `<div style="display:flex;justify-content:space-between;gap:8px;margin-bottom:6px;"><span><code>${esc(x.template)}</code> (${x.hits} hits)</span><button class="btn btn-ghost" style="padding:3px 8px;font-size:11px;" onclick="delShortcut('${esc(x.id)}')">Delete</button></div>`).join("")
          : "No learned shortcuts yet.";

        const rems = (await rRes.json()).reminders || [];
        document.getElementById("remList").innerHTML = rems.length
          ? rems.map(x => `<div style="display:flex;justify-content:space-between;gap:8px;margin-bottom:6px;"><span>${esc(x.text)} · <b>${esc(x.when || "")}</b></span><button class="btn btn-ghost" style="padding:3px 8px;font-size:11px;" onclick="delReminder('${esc(x.id)}')">Cancel</button></div>`).join("")
          : "No pending reminders.";
      } catch (e) {}
    }

    async function addMemory() {
      const el = document.getElementById("memInput");
      if (!el.value.trim()) return;
      await fetch("/api/memories", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ content: el.value.trim() }) });
      el.value = "";
      refreshBrainPanels();
    }
    async function delMemory(id) {
      await fetch("/api/memories/delete", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ id }) });
      refreshBrainPanels();
    }
    async function delShortcut(id) {
      await fetch("/api/shortcuts/delete", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ id }) });
      refreshBrainPanels();
    }
    async function addReminder() {
      const el = document.getElementById("remInput");
      if (!el.value.trim()) return;
      await fetch("/api/reminders", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ text: el.value.trim() }) });
      el.value = "";
      refreshBrainPanels();
    }
    async function delReminder(id) {
      await fetch("/api/reminders/delete", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ id }) });
      refreshBrainPanels();
    }

    async function saveConfig() {
      const vendor = document.getElementById("vendor").value;
      const model = document.getElementById("model").value.trim();
      const apiKey = document.getElementById("apiKey").value.trim();
      const provider = vendor + ":" + model;
      const decChoice = document.getElementById("decider").value;
      const decider = decChoice === "structured" ? "structured:" + provider : "local";
      const body = {
        provider,
        stt: document.getElementById("stt").value,
        voice_mode: document.getElementById("voiceMode").value,
        wake_word: document.getElementById("wakeWord").value === "true",
        hotkey: document.getElementById("hotkey").value,
        allow_cloud_stt: document.getElementById("allowCloudStt").value === "true",
        speak_replies: document.getElementById("speakReplies").value === "true",
        mode: document.getElementById("mode").value,
        decider,
        companion_mode: document.getElementById("companionMode").value,
        live_provider: document.getElementById("liveProvider").value.trim() || "gemini-live:gemini-4-live",
        confirmations: document.getElementById("confirmations").value === "true",
        visible_cursor: document.getElementById("visibleCursor").value === "true",
        cursor_speed: document.getElementById("cursorSpeed").value || "natural",
        vendor,
        api_key: apiKey,
      };
      const r = await fetch("/api/settings", {
        method: "POST",
        headers: {"Content-Type": "application/json"},
        body: JSON.stringify(body),
      });
      const out = await r.json();
      document.getElementById("apiKey").value = "";
      document.getElementById("keyStatus").textContent = out.message || "Saved!";
    }

    async function pingKey() {
      document.getElementById("keyStatus").textContent = "Testing connection...";
      const vendor = document.getElementById("vendor").value;
      const model = document.getElementById("model").value.trim();
      const apiKey = document.getElementById("apiKey").value.trim();
      const r = await fetch("/api/ping", {
        method: "POST",
        headers: {"Content-Type": "application/json"},
        body: JSON.stringify({spec: vendor + ":" + model, vendor, api_key: apiKey}),
      });
      const out = await r.json();
      document.getElementById("keyStatus").textContent = out.message;
    }

    async function runQuickTask() {
      const text = document.getElementById("quickTask").value.trim();
      if (!text) return;
      await fetch("/api/overlay/run", {
        method: "POST",
        headers: {"Content-Type": "application/json"},
        body: JSON.stringify({text}),
      });
      document.getElementById("quickTask").value = "";
    }

    refresh();
  </script>
</body>
</html>
"""


def _make_handler(overlay: FloatingOverlay):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, _fmt, *args):
            return

        def _send_cors(self) -> None:
            origin = self.headers.get("Origin", "")
            if origin in {"http://localhost:3000", "http://127.0.0.1:3000", f"http://{CONTROL_HOST}:{CONTROL_PORT}"}:
                self.send_header("Access-Control-Allow-Origin", origin)
                self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
                self.send_header("Access-Control-Allow-Headers", "Content-Type")

        def _json(self, code: int, data: dict[str, Any]) -> None:
            raw = json.dumps(data).encode("utf-8")
            self.send_response(code)
            self._send_cors()
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def _read_json(self) -> dict[str, Any]:
            n = int(self.headers.get("Content-Length", "0") or "0")
            if n <= 0 or n > 65536:
                return {}
            return json.loads(self.rfile.read(n).decode("utf-8"))

        def do_OPTIONS(self):
            self.send_response(HTTPStatus.NO_CONTENT)
            self._send_cors()
            self.end_headers()

        def do_GET(self):
            path = urlparse(self.path).path
            if path == "/":
                raw = _DASHBOARD_HTML.encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)
                return
            if path == "/mascot" or path.startswith("/mascot/"):
                mascot_dir = (Path(__file__).resolve().parents[3] / "zero-mascot").resolve()
                rel = "index.html" if path in ("/mascot", "/mascot/") else path.removeprefix("/mascot/").lstrip("/")
                target = (mascot_dir / rel).resolve()
                if (mascot_dir not in target.parents and target != mascot_dir) or not target.is_file():
                    self.send_error(HTTPStatus.NOT_FOUND, "Mascot asset not found")
                    return
                ext = target.suffix.lower()
                mime = {
                    ".html": "text/html; charset=utf-8",
                    ".js": "application/javascript; charset=utf-8",
                    ".mjs": "application/javascript; charset=utf-8",
                    ".json": "application/json; charset=utf-8",
                    ".css": "text/css; charset=utf-8",
                    ".png": "image/png",
                    ".svg": "image/svg+xml",
                }.get(ext, "application/octet-stream")
                raw = target.read_bytes()
                self.send_response(200)
                self.send_header("Content-Type", mime)
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)
                return
            if path.startswith("/assets/"):
                name = path.removeprefix("/assets/")
                if name in {"logo-bg.png", "logo-text.png", "logo-transparent.png"}:
                    asset = Path(__file__).resolve().parents[1] / "assets" / name
                    if asset.is_file():
                        raw = asset.read_bytes()
                        self.send_response(200)
                        self.send_header("Content-Type", "image/png")
                        self.send_header("Content-Length", str(len(raw)))
                        self.end_headers()
                        self.wfile.write(raw)
                        return
            if path == "/api/status":
                apply_keys_to_env()
                snap = overlay.runner.snapshot() if getattr(overlay, "runner", None) is not None else {}
                self._json(
                    200,
                    {
                        "ok": True,
                        "settings": load_settings(),
                        "saved_vendors": sorted(load_keys().keys()),
                        "local_capabilities": {
                            "windows_stt": sys.platform == "win32",
                            "winrt_ocr": sys.platform == "win32",
                            "ollama_installed": shutil.which("ollama") is not None,
                        },
                        "snapshot": snap,
                    },
                )
                return
            if path == "/api/metrics":
                snap = overlay.runner.snapshot() if getattr(overlay, "runner", None) is not None else {}
                self._json(200, {"ok": True, "metrics": snap.get("metrics", {})})
                return
            if path == "/api/diagnostics":
                from ..diagnostics import global_diagnostics

                diag = global_diagnostics()
                self._json(200, {"ok": True, "summary": diag.summary(), "recent": diag.recent(limit=40)})
                return
            if path == "/api/background":
                from ..proactive import global_proactive_agent

                self._json(200, {"ok": True, "background": global_proactive_agent().status_snapshot()})
                return
            if path == "/api/skills":
                runner = getattr(overlay, "runner", None)
                store = getattr(runner, "skill_store", None)
                if store is None:
                    self._json(200, {"ok": True, "skills": [], "runs": []})
                    return
                self._json(200, {"ok": True, "skills": [s.to_dict() for s in store.list_all()], "runs": store.recent_runs(20)})
                return
            if path == "/api/devices":
                runner = getattr(overlay, "runner", None)
                hub = getattr(runner, "sync_hub", None)
                self._json(200, {"ok": True, "devices": hub.list_devices() if hub is not None else []})
                return
            if path == "/api/sync/status":
                runner = getattr(overlay, "runner", None)
                hub = getattr(runner, "sync_hub", None)
                self._json(200, {"ok": True, "sync": hub.status_snapshot() if hub is not None else {"active_devices": 0, "tasks": [], "recent_audit": []}})
                return
            if path == "/api/memories":
                runner = getattr(overlay, "runner", None)
                items = runner.memory_store.list_active(limit=100) if (runner is not None and getattr(runner, "memory_store", None) is not None) else []
                self._json(200, {"ok": True, "memories": items})
                return
            if path == "/api/memories/export":
                runner = getattr(overlay, "runner", None)
                items = runner.memory_store.export_all() if (runner is not None and getattr(runner, "memory_store", None) is not None) else []
                self._json(200, {"ok": True, "count": len(items), "memories": items})
                return
            if path == "/api/shortcuts":
                runner = getattr(overlay, "runner", None)
                items = runner.shortcuts.list_all(limit=100) if (runner is not None and getattr(runner, "shortcuts", None) is not None) else []
                self._json(200, {"ok": True, "shortcuts": items})
                return
            if path == "/api/routines":
                runner = getattr(overlay, "runner", None)
                items = runner.routine_store.list_all(limit=100) if (runner is not None and getattr(runner, "routine_store", None) is not None) else []
                self._json(200, {"ok": True, "routines": items})
                return
            if path == "/api/reminders":
                from ..reminders import format_fire_time

                runner = getattr(overlay, "runner", None)
                raw_items = runner.reminders.list_pending(limit=100) if (runner is not None and getattr(runner, "reminders", None) is not None) else []
                items = [{**r, "when": format_fire_time(float(r["fire_at"]))} for r in raw_items]
                self._json(200, {"ok": True, "reminders": items})
                return
            if path == "/api/events":
                runner = getattr(overlay, "runner", None)
                if runner is None:
                    self._json(503, {"error": "runner unavailable"})
                    return
                q: queue.Queue[dict[str, Any]] = queue.Queue(maxsize=64)

                def _on_ev(ev: dict[str, Any]) -> None:
                    try:
                        q.put_nowait(ev)
                    except queue.Full:
                        pass

                self.send_response(200)
                self._send_cors()
                self.send_header("Content-Type", "text/event-stream")
                self.send_header("Cache-Control", "no-cache")
                self.send_header("Connection", "keep-alive")
                self.end_headers()
                runner.subscribe_events(_on_ev)
                try:
                    init = json.dumps({"type": "snapshot", **runner.snapshot()}).encode("utf-8")
                    self.wfile.write(b"data: " + init + b"\n\n")
                    self.wfile.flush()
                    while True:
                        try:
                            ev = q.get(timeout=15.0)
                            payload = json.dumps(ev).encode("utf-8")
                            self.wfile.write(b"data: " + payload + b"\n\n")
                        except queue.Empty:
                            self.wfile.write(b": keepalive\n\n")
                        self.wfile.flush()
                except (BrokenPipeError, ConnectionResetError, OSError):
                    pass
                finally:
                    runner.unsubscribe_events(_on_ev)
                return
            self._json(404, {"error": "not found"})

        def do_POST(self):
            path = urlparse(self.path).path
            body = self._read_json()
            if path in ("/api/settings", "/api/handoff"):
                vendor = str(body.get("vendor") or "").strip().lower()
                api_key = str(body.get("api_key") or "").strip()
                if not vendor and body.get("provider"):
                    vendor, _ = split_spec(str(body["provider"]))
                if vendor and api_key:
                    save_key(vendor, api_key)
                saved = save_settings(body)
                from ..act import windows_layout

                windows_layout.set_visible_cursor(bool(saved.get("visible_cursor", True)))
                windows_layout.set_cursor_speed(str(saved.get("cursor_speed", "natural")))
                apply_keys_to_env(overwrite=bool(api_key))
                if overlay.root is not None:
                    overlay.root.after(0, lambda: overlay.mode_var.set(str(saved.get("mode", "live")).upper()))
                    if hasattr(overlay, "reload_voice_settings"):
                        start_active = bool(body.get("start_active", path == "/api/handoff"))
                        overlay.reload_voice_settings(start_active=start_active)
                msg = f"Saved {saved['provider']} ({'key encrypted with DPAPI' if api_key else 'settings updated'})."
                self._json(200, {"ok": True, "settings": saved, "message": msg})
                return
            if path == "/api/ping":
                apply_keys_to_env()
                spec = str(body.get("spec") or load_settings()["provider"])
                vendor = str(body.get("vendor") or "").strip().lower()
                api_key = str(body.get("api_key") or "").strip()
                if not vendor:
                    vendor, _ = split_spec(spec)
                if vendor and api_key:
                    save_key(vendor, api_key)
                    apply_keys_to_env(overwrite=True)
                from ..cli import _ping

                cfg = load_config(None, {"provider": spec})
                ok, detail = asyncio.run(_ping(spec, cfg))
                self._json(200, {"ok": ok, "status": "ok" if ok else "fail", "message": f"{spec}: {detail}"})
                return
            if path == "/api/memories":
                runner = getattr(overlay, "runner", None)
                content = str(body.get("content") or "").strip()
                if runner is None or not content:
                    self._json(400, {"error": "content is required"})
                    return
                res = runner.memory_store.remember(
                    content,
                    fact_key=str(body.get("fact_key") or ""),
                    category=str(body.get("category") or "fact"),
                    source="user",
                )
                self._json(200, {"ok": True, "memory": res})
                return
            if path == "/api/memories/delete":
                runner = getattr(overlay, "runner", None)
                target = str(body.get("id") or body.get("key") or "").strip()
                if runner is None or not target:
                    self._json(400, {"error": "id is required"})
                    return
                self._json(200, {"ok": True, "deleted": runner.memory_store.forget(target)})
                return
            if path == "/api/memories/edit":
                runner = getattr(overlay, "runner", None)
                mid = str(body.get("id") or "").strip()
                content = str(body.get("content") or "").strip()
                if runner is None or not mid or not content:
                    self._json(400, {"error": "id and content are required"})
                    return
                res = runner.memory_store.edit(mid, content, category=body.get("category"))
                self._json(200, {"ok": res.get("status") == "updated", "memory": res})
                return
            if path == "/api/memories/clear":
                runner = getattr(overlay, "runner", None)
                if runner is None:
                    self._json(503, {"error": "runner unavailable"})
                    return
                cat = str(body.get("category") or "").strip()
                deleted = runner.memory_store.clear_category(cat) if cat else runner.memory_store.clear_all()
                self._json(200, {"ok": True, "deleted": deleted, "category": cat or "all"})
                return
            if path == "/api/shortcuts/delete":
                runner = getattr(overlay, "runner", None)
                sid = str(body.get("id") or "").strip()
                if runner is None or not sid:
                    self._json(400, {"error": "id is required"})
                    return
                self._json(200, {"ok": True, "deleted": runner.shortcuts.delete(sid)})
                return
            if path == "/api/routines":
                runner = getattr(overlay, "runner", None)
                name = str(body.get("name") or "").strip()
                steps = body.get("steps")
                if runner is None or not name or not isinstance(steps, list) or not steps:
                    self._json(400, {"error": "name and non-empty steps list are required"})
                    return
                self._json(200, {"ok": True, "routine": runner.routine_store.save(name, [str(s) for s in steps])})
                return
            if path == "/api/routines/delete":
                runner = getattr(overlay, "runner", None)
                target = str(body.get("id") or body.get("name") or "").strip()
                if runner is None or not target:
                    self._json(400, {"error": "id or name is required"})
                    return
                self._json(200, {"ok": True, "deleted": runner.routine_store.delete(target)})
                return
            if path == "/api/routines/update":
                runner = getattr(overlay, "runner", None)
                target = str(body.get("id") or body.get("name") or "").strip()
                if runner is None or not target:
                    self._json(400, {"error": "id or name is required"})
                    return
                if "new_name" in body:
                    ok = runner.routine_store.rename(target, str(body["new_name"]))
                    self._json(200, {"ok": ok})
                    return
                if "paused" in body:
                    ok = runner.routine_store.set_paused(target, bool(body["paused"]))
                    self._json(200, {"ok": ok})
                    return
                updated = runner.routine_store.edit(
                    target,
                    steps=body.get("steps"),
                    description=body.get("description"),
                    trigger_phrase=body.get("trigger_phrase"),
                )
                self._json(200, {"ok": updated is not None, "routine": updated})
                return
            if path == "/api/reminders":
                from ..reminders import parse_reminder

                runner = getattr(overlay, "runner", None)
                text = str(body.get("text") or "").strip()
                if runner is None or not text:
                    self._json(400, {"error": "text is required"})
                    return
                parsed = parse_reminder(text)
                if parsed is None:
                    self._json(400, {"error": "Include a time like 'in 5 minutes' or 'at 6:30 pm'"})
                    return
                msg, fire_at = parsed
                self._json(200, {"ok": True, "reminder": runner.reminders.add(msg, fire_at)})
                return
            if path == "/api/reminders/delete":
                runner = getattr(overlay, "runner", None)
                rid = str(body.get("id") or "").strip()
                if runner is None or not rid:
                    self._json(400, {"error": "id is required"})
                    return
                self._json(200, {"ok": True, "deleted": runner.reminders.cancel(rid)})
                return
            if path == "/api/overlay/run":
                text = str(body.get("text") or "").strip()
                if not text:
                    self._json(400, {"error": "text is required"})
                    return
                overlay.runner.run_text(text)
                self._json(200, {"ok": True})
                return
            if path == "/api/overlay/stop":
                overlay.runner.stop()
                self._json(200, {"ok": True})
                return
            if path == "/api/overlay/pause":
                self._json(200, {"ok": overlay.runner.pause_task()})
                return
            if path == "/api/overlay/resume":
                self._json(200, {"ok": overlay.runner.resume_task()})
                return
            if path == "/api/overlay/steer":
                text = str(body.get("text") or "").strip()
                if not text:
                    self._json(400, {"error": "text is required"})
                    return
                ok = overlay.runner.steer_task(text)
                if not ok:
                    overlay.runner.run_text(text)
                self._json(200, {"ok": True, "steered": ok})
                return
            if path == "/api/background/control":
                from ..proactive import global_proactive_agent

                agent = global_proactive_agent()
                action = str(body.get("action") or "").strip().lower()
                if action == "pause_all":
                    agent.pause_all()
                elif action == "resume_all":
                    agent.resume_all()
                elif action == "stop_all":
                    agent.stop_all()
                elif action == "cancel":
                    agent.cancel_task(str(body.get("task_id") or ""))
                elif action == "allow_app":
                    agent.allow_app(str(body.get("app") or ""))
                elif action == "revoke_app":
                    agent.revoke_app(str(body.get("app") or ""))
                elif action == "dismiss":
                    agent.dismiss_notification(str(body.get("notification_id") or ""))
                elif action == "quiet":
                    agent.set_quiet_mode(bool(body.get("enabled", True)))
                self._json(200, {"ok": True, "background": agent.status_snapshot()})
                return
            if path == "/api/skills":
                runner = getattr(overlay, "runner", None)
                store = getattr(runner, "skill_store", None)
                if store is None:
                    self._json(503, {"error": "skill store unavailable"})
                    return
                spec, err = store.import_skill(body)
                if spec is None:
                    self._json(400, {"error": err})
                    return
                self._json(200, {"ok": True, "skill": spec.to_dict()})
                return
            if path == "/api/skills/toggle":
                runner = getattr(overlay, "runner", None)
                store = getattr(runner, "skill_store", None)
                if store is None or not body.get("skill_id"):
                    self._json(400, {"error": "skill_id required"})
                    return
                self._json(200, {"ok": store.set_enabled(str(body["skill_id"]), bool(body.get("enabled", True)))})
                return
            if path == "/api/skills/delete":
                runner = getattr(overlay, "runner", None)
                store = getattr(runner, "skill_store", None)
                if store is None or not body.get("skill_id"):
                    self._json(400, {"error": "skill_id required"})
                    return
                self._json(200, {"ok": store.delete(str(body["skill_id"]))})
                return
            if path == "/api/devices/revoke":
                runner = getattr(overlay, "runner", None)
                hub = getattr(runner, "sync_hub", None)
                did = str(body.get("device_id") or "").strip()
                if hub is None or not did:
                    self._json(400, {"error": "device_id required"})
                    return
                self._json(200, {"ok": hub.revoke_device(did)})
                return
            self._json(404, {"error": "not found"})

    return Handler


def launch_desktop_ui(open_dashboard: bool = True) -> int:
    """Start the local Control Center server and show the floating TheZero orb overlay."""
    apply_keys_to_env()
    url = f"http://{CONTROL_HOST}:{CONTROL_PORT}"

    overlay_holder: list[FloatingOverlay] = []

    def open_dash():
        _open_app_window(url)

    def quit_all():
        if overlay_holder:
            overlay_holder[0].close()

    overlay = FloatingOverlay(on_open_dashboard=open_dash, on_quit=quit_all)
    overlay_holder.append(overlay)

    server = ThreadingHTTPServer((CONTROL_HOST, CONTROL_PORT), _make_handler(overlay))
    srv_thread = threading.Thread(target=server.serve_forever, daemon=True)
    srv_thread.start()

    if open_dashboard:
        open_dash()

    try:
        overlay.start()
    finally:
        server.shutdown()
        server.server_close()
    return 0
