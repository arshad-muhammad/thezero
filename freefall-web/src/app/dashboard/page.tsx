"use client";

import React, { useEffect, useState } from "react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import {
  Apple,
  CheckCircle2,
  Download,
  KeyRound,
  LogOut,
  Mic,
  Monitor,
  Play,
  RefreshCw,
  ShieldCheck,
  Sparkles,
} from "lucide-react";
import { FreefallDroplet, FreefallLogo } from "@/components/FreefallMark";

const PROVIDERS = [
  { id: "gemini", label: "Google Gemini", defaultModel: "gemini-3.1-flash-lite" },
  { id: "openai", label: "OpenAI", defaultModel: "gpt-6-luna" },
  { id: "anthropic", label: "Anthropic Claude", defaultModel: "claude-haiku-5-5" },
  { id: "openrouter", label: "OpenRouter", defaultModel: "google/gemini-3.1-flash-lite" },
  { id: "deepseek", label: "DeepSeek", defaultModel: "deepseek-flash" },
  { id: "ollama", label: "Ollama (Local)", defaultModel: "qwen3-vl:8b" },
];

export default function DashboardPage() {
  const router = useRouter();
  const [user, setUser] = useState<{ id: string; name: string; email: string } | null>(null);
  const [loadingUser, setLoadingUser] = useState(true);

  const [vendor, setVendor] = useState("gemini");
  const [model, setModel] = useState("gemini-3.1-flash-lite");
  const [apiKey, setApiKey] = useState("");
  const [stt, setStt] = useState("gemini:gemini-3.1-flash-lite");
  const [mode, setMode] = useState<"live" | "dry-run">("live");
  const [companionMode, setCompanionMode] = useState<"standard" | "live">("standard");
  const [liveProvider, setLiveProvider] = useState("gemini-live:gemini-4-live");

  const [pingStatus, setPingStatus] = useState<{ ok: boolean; text: string } | null>(null);
  const [desktopOnline, setDesktopOnline] = useState(false);
  const [liveStatus, setLiveStatus] = useState<{ state: string; detail: string; partial?: string; answer?: string } | null>(null);
  const [syncMessage, setSyncMessage] = useState("");

  useEffect(() => {
    fetch("/api/auth/me")
      .then((r) => r.json())
      .then((data) => {
        if (!data.user) {
          router.replace("/auth");
          return;
        }
        setUser(data.user);
      })
      .finally(() => setLoadingUser(false));
  }, [router]);

  async function checkDesktop() {
    try {
      const r = await fetch("http://127.0.0.1:8768/api/status", {
        signal: AbortSignal.timeout(1500),
      });
      if (r.ok) {
        const data = await r.json();
        setDesktopOnline(true);
        if (data.snapshot && data.snapshot.state) {
          setLiveStatus(data.snapshot);
        }
      } else {
        setDesktopOnline(false);
      }
    } catch {
      setDesktopOnline(false);
    }
  }

  useEffect(() => {
    let active = true;
    const poll = async () => {
      try {
        const r = await fetch("http://127.0.0.1:8768/api/status", {
          signal: AbortSignal.timeout(1500),
        });
        if (!active) return;
        if (r.ok) {
          const data = await r.json();
          setDesktopOnline(true);
          if (data.snapshot && data.snapshot.state) {
            setLiveStatus(data.snapshot);
          }
        } else {
          setDesktopOnline(false);
        }
      } catch {
        if (active) setDesktopOnline(false);
      }
    };
    const timer = setTimeout(poll, 0);
    const id = setInterval(poll, 4000);
    return () => {
      active = false;
      clearTimeout(timer);
      clearInterval(id);
    };
  }, []);

  useEffect(() => {
    if (!desktopOnline) return;
    const es = new EventSource("http://127.0.0.1:8768/api/events");
    es.onmessage = (msg) => {
      try {
        const ev = JSON.parse(msg.data);
        setLiveStatus((prev) => ({
          state: ev.state || prev?.state || "idle",
          detail: ev.detail || prev?.detail || "",
          partial: ev.type === "partial" ? ev.text : ev.partial ?? prev?.partial,
          answer: ev.type === "answer" ? ev.text : ev.answer ?? prev?.answer,
        }));
      } catch {
        // Ignore malformed SSE event frames
      }
    };
    return () => es.close();
  }, [desktopOnline]);

  function onVendorChange(nextVendor: string) {
    setVendor(nextVendor);
    const found = PROVIDERS.find((p) => p.id === nextVendor);
    if (found) setModel(found.defaultModel);
    if (nextVendor === "gemini") {
      setStt("gemini:gemini-3.1-flash-lite");
      setLiveProvider("gemini-live:gemini-4-live");
    }
    if (nextVendor === "openai") {
      setStt("openai:gpt-4o-mini-transcribe");
      setLiveProvider("openai-realtime:gpt-realtime-2.1");
    }
  }

  async function testKey() {
    setPingStatus({ ok: true, text: "Testing API key..." });
    const res = await fetch("/api/ping", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ vendor, model, apiKey }),
    });
    const data = await res.json();
    setPingStatus({ ok: Boolean(data.ok), text: data.message || "Done." });
  }

  async function syncToDesktop() {
    setSyncMessage("");
    try {
      const res = await fetch("http://127.0.0.1:8768/api/handoff", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          provider: `${vendor}:${model}`,
          vendor,
          api_key: apiKey,
          stt,
          mode,
          companion_mode: companionMode,
          live_provider: liveProvider,
          start_active: true,
          decider: "local",
          account_email: user?.email || "",
        }),
      });
      const data = await res.json();
      if (!res.ok) {
        setSyncMessage(data.error || "Could not sync to desktop app.");
        return;
      }
      setSyncMessage(
        "Synced! Your floating TheZero orb is ready—click it anywhere on screen to speak."
      );
      setApiKey("");
    } catch {
      setSyncMessage("TheZero Desktop isn't running yet. Download & run the launcher below first.");
    }
  }

  async function logout() {
    await fetch("/api/auth/logout", { method: "POST" });
    router.push("/");
  }

  if (loadingUser) {
    return (
      <div className="min-h-screen bg-white flex items-center justify-center text-slate-500 text-sm">
        Loading your workspace...
      </div>
    );
  }

  return (
    <div className="min-h-screen bg-[#F8FAFC] text-[#0F172A]">
      <header className="sticky top-0 z-40 bg-white/90 backdrop-blur-md border-b border-slate-200/70">
        <div className="mx-auto flex h-14 max-w-[1140px] items-center justify-between px-4 sm:px-6">
          <Link href="/" className="flex items-center">
            <FreefallLogo size={22} />
          </Link>
          <div className="flex items-center gap-3">
            <span className="hidden sm:inline text-[12px] font-medium text-slate-600">
              {user?.name} · {user?.email}
            </span>
            <button
              type="button"
              onClick={logout}
              className="inline-flex items-center gap-1.5 rounded-full border border-slate-200 bg-white px-3 py-1.5 text-[12px] font-semibold text-slate-700 hover:bg-slate-50 cursor-pointer"
            >
              <LogOut className="h-3.5 w-3.5" />
              <span>Sign out</span>
            </button>
          </div>
        </div>
      </header>

      <section className="px-3 sm:px-6 pt-4">
        <div className="relative mx-auto max-w-[1140px] rounded-[26px] overflow-hidden border border-slate-200/70 shadow-sm px-6 sm:px-10 py-8">
          <div
            aria-hidden="true"
            className="absolute inset-0 bg-cover bg-bottom"
            style={{ backgroundImage: "url('/images/sunset-clouds.jpg')" }}
          />
          <div
            aria-hidden="true"
            className="absolute inset-0 bg-gradient-to-b from-[#9EB8E8]/90 via-[#B7C7EC]/72 to-[#F7C6A8]/45"
          />
          <div className="relative z-10 flex flex-col sm:flex-row sm:items-center justify-between gap-4">
            <div className="flex items-center gap-3.5">
              <FreefallDroplet size={44} />
              <div>
                <h1 className="text-[24px] sm:text-[30px] font-extrabold tracking-tight text-[#0B1221]">
                  Set up TheZero Desktop
                </h1>
                <p className="text-[13.5px] text-[#0B1221]/80 font-medium">
                  Connect any API key, download the desktop app, and start the floating voice orb.
                </p>
              </div>
            </div>
            <div className="inline-flex items-center gap-2 rounded-full bg-white/90 px-3.5 py-1.5 text-[12px] font-semibold text-[#0B1221] shadow-xs">
              <span
                className={`h-2.5 w-2.5 rounded-full ${
                  desktopOnline ? "bg-emerald-500" : "bg-amber-500"
                }`}
              />
              <span>{desktopOnline ? "Desktop Overlay Connected" : "Desktop App Not Detected"}</span>
              <button
                type="button"
                onClick={checkDesktop}
                aria-label="Refresh status"
                className="text-slate-400 hover:text-slate-700 cursor-pointer"
              >
                <RefreshCw className="h-3.5 w-3.5" />
              </button>
            </div>
          </div>
        </div>
      </section>

      <main className="mx-auto max-w-[1140px] px-3 sm:px-6 py-6 grid grid-cols-1 lg:grid-cols-12 gap-5">
        {/* Step 1 & 2: Provider + API key */}
        <div className="lg:col-span-7 rounded-[24px] bg-white border border-slate-200/80 p-6 shadow-xs space-y-5">
          <div className="flex items-center gap-2">
            <KeyRound className="h-4 w-4 text-[#FF5A36]" />
            <h2 className="text-[16px] font-bold text-[#0B1221]">
              1. Connect your AI Provider &amp; Voice
            </h2>
          </div>

          <div className="grid grid-cols-1 sm:grid-cols-2 gap-3.5">
            <div>
              <label className="block text-[12px] font-semibold text-slate-600 mb-1">
                Provider
              </label>
              <select
                value={vendor}
                onChange={(e) => onVendorChange(e.target.value)}
                className="w-full rounded-xl border border-slate-200 bg-white px-3 py-2 text-[13px] focus:outline-none focus:ring-2 focus:ring-[#FF5A36]/25"
              >
                {PROVIDERS.map((p) => (
                  <option key={p.id} value={p.id}>
                    {p.label}
                  </option>
                ))}
              </select>
            </div>
            <div>
              <label className="block text-[12px] font-semibold text-slate-600 mb-1">
                Model ID
              </label>
              <input
                value={model}
                onChange={(e) => setModel(e.target.value)}
                className="w-full rounded-xl border border-slate-200 bg-white px-3 py-2 text-[13px] focus:outline-none focus:ring-2 focus:ring-[#FF5A36]/25"
              />
            </div>
          </div>

          <div>
            <label className="block text-[12px] font-semibold text-slate-600 mb-1">
              API Key (sent straight to your local desktop DPAPI vault—never stored on web)
            </label>
            <div className="flex gap-2">
              <input
                type="password"
                value={apiKey}
                onChange={(e) => setApiKey(e.target.value)}
                placeholder={vendor === "ollama" ? "No key needed for local Ollama" : "Paste your API key"}
                className="flex-1 rounded-xl border border-slate-200 bg-white px-3 py-2 text-[13px] focus:outline-none focus:ring-2 focus:ring-[#FF5A36]/25"
              />
              <button
                type="button"
                onClick={testKey}
                className="rounded-xl bg-slate-100 px-4 py-2 text-[12.5px] font-semibold text-slate-800 hover:bg-slate-200 transition-colors cursor-pointer"
              >
                Test Key
              </button>
            </div>
            {pingStatus && (
              <p
                className={`mt-2 text-[12px] font-medium ${
                  pingStatus.ok ? "text-emerald-700" : "text-rose-600"
                }`}
              >
                {pingStatus.text}
              </p>
            )}
          </div>

          <div className="grid grid-cols-1 sm:grid-cols-2 gap-3.5 pt-1">
            <div>
              <label className="block text-[12px] font-semibold text-slate-600 mb-1">
                <span className="inline-flex items-center gap-1">
                  <Mic className="h-3.5 w-3.5 text-[#FF5A36]" /> Voice Transcription (STT)
                </span>
              </label>
              <select
                value={stt}
                onChange={(e) => setStt(e.target.value)}
                className="w-full rounded-xl border border-slate-200 bg-white px-3 py-2 text-[13px]"
              >
                <option value="gemini:gemini-3.1-flash-lite">Gemini STT (uses Gemini key)</option>
                <option value="openai:gpt-4o-mini-transcribe">OpenAI Transcribe</option>
                <option value="parakeet:v3">Parakeet v3 (Offline on PC)</option>
                <option value="whisper-local">Whisper Local (127.0.0.1:8178)</option>
              </select>
            </div>
            <div>
              <label className="block text-[12px] font-semibold text-slate-600 mb-1">
                <span className="inline-flex items-center gap-1">
                  <ShieldCheck className="h-3.5 w-3.5 text-[#FF5A36]" /> Autonomy Mode
                </span>
              </label>
              <select
                value={mode}
                onChange={(e) => setMode(e.target.value as "live" | "dry-run")}
                className="w-full rounded-xl border border-slate-200 bg-white px-3 py-2 text-[13px]"
              >
                <option value="live">Live Control (click, type &amp; open apps)</option>
                <option value="dry-run">Dry-run Preview (clicks nothing)</option>
              </select>
            </div>
          </div>

          <div className="grid grid-cols-1 sm:grid-cols-2 gap-3.5 pt-1">
            <div>
              <label className="block text-[12px] font-semibold text-slate-600 mb-1">
                Companion Mode
              </label>
              <select
                value={companionMode}
                onChange={(e) => setCompanionMode(e.target.value as "standard" | "live")}
                className="w-full rounded-xl border border-slate-200 bg-white px-3 py-2 text-[13px]"
              >
                <option value="standard">Standard (Local instant + Vision Brain)</option>
                <option value="live">Live Companion (Realtime audio + vision)</option>
              </select>
            </div>
            <div>
              <label className="block text-[12px] font-semibold text-slate-600 mb-1">
                Live Companion Model
              </label>
              <input
                value={liveProvider}
                onChange={(e) => setLiveProvider(e.target.value)}
                className="w-full rounded-xl border border-slate-200 bg-white px-3 py-2 text-[13px]"
              />
            </div>
          </div>

          {desktopOnline && liveStatus && (
            <div className="rounded-xl border border-slate-200 bg-slate-50 px-3.5 py-2.5 text-[12px] text-slate-700 space-y-1">
              <div className="flex items-center justify-between font-semibold">
                <span className="text-[#0B1221]">Live State: {liveStatus.state}</span>
                <span className="text-slate-500">{liveStatus.detail}</span>
              </div>
              {liveStatus.partial && (
                <div className="italic text-blue-800">&ldquo;{liveStatus.partial}&rdquo;</div>
              )}
              {liveStatus.answer && (
                <div className="text-slate-800">{liveStatus.answer}</div>
              )}
            </div>
          )}

          <div className="pt-2 flex flex-wrap items-center gap-3">
            <button
              type="button"
              onClick={syncToDesktop}
              className="inline-flex items-center gap-2 rounded-full bg-[#FF5A36] px-5 py-2.5 text-[13px] font-bold text-white shadow-sm hover:bg-[#E34A1C] transition-colors cursor-pointer"
            >
              <Play className="h-3.5 w-3.5 fill-current" />
              <span>Connect &amp; Start Active</span>
            </button>
            {syncMessage && (
              <span className="inline-flex items-center gap-1.5 text-[12px] font-medium text-slate-700">
                <CheckCircle2 className="h-4 w-4 text-emerald-500 shrink-0" />
                {syncMessage}
              </span>
            )}
          </div>
        </div>

        {/* Step 3: Download Desktop App */}
        <div className="lg:col-span-5 rounded-[24px] bg-white border border-slate-200/80 p-6 shadow-xs flex flex-col justify-between space-y-5">
          <div className="space-y-4">
            <div className="flex items-center gap-2">
              <Sparkles className="h-4 w-4 text-[#FF5A36]" />
              <h2 className="text-[16px] font-bold text-[#0B1221]">
                2. Download Desktop Overlay
              </h2>
            </div>
            <p className="text-[13px] leading-relaxed text-slate-600">
              Install and launch the desktop companion to show the always-on-top floating voice orb across Chrome, Explorer, and every app.
            </p>

            <div className="rounded-2xl border border-slate-200 bg-slate-50/70 p-4 space-y-3">
              <div className="flex items-center justify-between">
                <span className="inline-flex items-center gap-2 text-[13px] font-bold text-[#0B1221]">
                  <Monitor className="h-4 w-4 text-[#FF5A36]" />
                  Windows 10 / 11
                </span>
                <span className="rounded-full bg-emerald-100 text-emerald-800 px-2 py-0.5 text-[10px] font-bold">
                  Ready
                </span>
              </div>
              <a
                href="/api/download/windows"
                className="w-full inline-flex items-center justify-center gap-2 rounded-full bg-[#0B1221] px-4 py-2 text-[12.5px] font-semibold text-white hover:bg-[#17233D] transition-colors"
              >
                <Download className="h-3.5 w-3.5" />
                <span>Download Windows Launcher (.bat)</span>
              </a>
              <p className="text-[11.5px] text-slate-500">
                Or run <code className="font-mono bg-white px-1.5 py-0.5 rounded border border-slate-200">thezero ui</code> inside your terminal.
              </p>
            </div>

            <div className="rounded-2xl border border-slate-200 bg-slate-50/70 p-4 space-y-2.5">
              <div className="flex items-center justify-between">
                <span className="inline-flex items-center gap-2 text-[13px] font-bold text-[#0B1221]">
                  <Apple className="h-4 w-4" />
                  macOS 14+ (Apple Silicon)
                </span>
              </div>
              <a
                href="https://github.com/walidboulanouar/freefall/releases"
                target="_blank"
                rel="noreferrer"
                className="w-full inline-flex items-center justify-center gap-2 rounded-full border border-slate-300 bg-white px-4 py-2 text-[12.5px] font-semibold text-[#0B1221] hover:bg-slate-100 transition-colors"
              >
                <Download className="h-3.5 w-3.5" />
                <span>Download macOS App</span>
              </a>
            </div>
          </div>

          <div className="rounded-xl bg-[#FFF4F0] border border-[#FF5A36]/25 p-3.5 text-[12px] text-slate-700">
            <strong className="text-[#0B1221]">Try multi-step voice:</strong> click the floating orb and say{" "}
            <em>&ldquo;open Chrome, open YouTube and Instagram, open ChatGPT&rdquo;</em>. Press <b>Esc twice</b> anytime to stop.
          </div>
        </div>
      </main>
    </div>
  );
}
