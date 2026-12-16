import React from "react";
import Link from "next/link";
import {
  Apple,
  BatteryFull,
  Check,
  ChevronRight,
  Folder,
  Inbox,
  Mail,
  Mic,
  Monitor,
  Search,
  Send,
  Sparkles,
  Star,
  Users,
  Wifi,
} from "lucide-react";
import { FreefallDroplet } from "./FreefallMark";

const DIRECTORY_ROWS = [
  {
    name: "Jev Alvarez",
    role: "Design Systems · San Francisco",
    time: "Active",
    selected: true,
    initials: "JA",
    color: "bg-[#FF5A36]/15 text-[#D93814]",
  },
  {
    name: "Maya Lin",
    role: "Accessibility Engineering",
    time: "2m",
    selected: false,
    initials: "ML",
    color: "bg-sky-100 text-sky-700",
  },
  {
    name: "Liam O'Connor",
    role: "macOS Runtime & Swift",
    time: "14m",
    selected: false,
    initials: "LO",
    color: "bg-violet-100 text-violet-700",
  },
  {
    name: "Priya Nair",
    role: "Vision & Grounding Models",
    time: "1h",
    selected: false,
    initials: "PN",
    color: "bg-emerald-100 text-emerald-700",
  },
  {
    name: "Noah Becker",
    role: "Local Inference · Ollama",
    time: "3h",
    selected: false,
    initials: "NB",
    color: "bg-amber-100 text-amber-700",
  },
  {
    name: "Elena Rostova",
    role: "Safety & Guardrails",
    time: "Yesterday",
    selected: false,
    initials: "ER",
    color: "bg-rose-100 text-rose-700",
  },
];

const AGENT_STEPS = [
  { label: "Capture active screen", done: true },
  { label: "Locate Directory search bar", done: true },
  { label: 'Type "Jev" and focus result', done: true },
  { label: "Verify contact card opened", done: false },
];

export function HeroSection() {
  return (
    <section className="px-3 sm:px-6 pt-3 pb-6">
      <div className="relative mx-auto max-w-[1220px] overflow-hidden rounded-[28px] border border-slate-200/70 shadow-[0_24px_80px_-24px_rgba(15,23,42,0.18)]">
        {/* Dreamy sky-to-sunset-clouds backdrop */}
        <div
          aria-hidden="true"
          className="absolute inset-0 bg-cover bg-bottom"
          style={{ backgroundImage: "url('/images/sunset-clouds.jpg')" }}
        />
        <div
          aria-hidden="true"
          className="absolute inset-0 bg-gradient-to-b from-[#9EB8E8]/88 via-[#B7C7EC]/62 to-[#F7C6A8]/30"
        />

        <div className="relative z-10 px-4 sm:px-10 pt-12 sm:pt-16 pb-8 sm:pb-10">
          {/* Floating 3D glossy droplet mascot on upper-right */}
          <div className="pointer-events-none hidden sm:block absolute right-14 md:right-24 top-12 md:top-16 animate-float-droplet">
            <FreefallDroplet size={84} />
          </div>

          {/* Hero copy */}
          <div className="mx-auto max-w-2xl text-center">
            <h1 className="text-[40px] sm:text-[58px] font-extrabold tracking-[-0.035em] leading-[1.04] text-[#0B1221]">
              Speak, it listens.
            </h1>
            <p className="mt-4 mx-auto max-w-lg text-[15px] sm:text-[16.5px] leading-relaxed font-medium text-[#1E293B]/85">
              Voice and screen agent for Windows and macOS that works with any
              model. Click the floating orb, speak naturally, and let TheZero
              handle every click, tab, and workflow.
            </p>
            <div className="mt-6 flex flex-wrap items-center justify-center gap-3">
              <Link
                href="/auth"
                className="inline-flex items-center gap-2 rounded-full bg-[#0B1221] px-5 py-2.5 text-[13.5px] font-semibold text-white shadow-[0_10px_24px_-6px_rgba(11,18,33,0.45)] hover:bg-[#17233D] transition-all hover:-translate-y-0.5"
              >
                <Monitor className="h-4 w-4" />
                <span>Connect Key &amp; Download (Windows)</span>
              </Link>
              <a
                href="#install"
                className="inline-flex items-center gap-2 rounded-full bg-white/95 px-5 py-2.5 text-[13.5px] font-semibold text-[#0B1221] shadow-sm hover:bg-white transition-all hover:-translate-y-0.5"
              >
                <Apple className="h-4 w-4" />
                <span>macOS App</span>
              </a>
            </div>
          </div>

          {/* Translucent macOS desktop frame showcase */}
          <div className="mt-9 sm:mt-11 mx-auto max-w-[1000px] rounded-[20px] border border-white/70 bg-white/40 backdrop-blur-xl shadow-[0_32px_90px_-20px_rgba(15,23,42,0.28)] overflow-hidden">
            {/* macOS top menu bar */}
            <div className="flex items-center justify-between px-4 py-1.5 bg-white/60 border-b border-white/50 text-[11px] font-medium text-slate-700">
              <div className="flex items-center gap-3.5">
                <span className="font-bold text-slate-900"></span>
                <span className="font-semibold text-slate-900">Directory</span>
                <span className="hidden sm:inline text-slate-600">File</span>
                <span className="hidden sm:inline text-slate-600">Edit</span>
                <span className="hidden sm:inline text-slate-600">View</span>
                <span className="hidden sm:inline text-slate-600">Window</span>
              </div>
              <div className="flex items-center gap-2.5 text-slate-700">
                <Wifi className="h-3 w-3" />
                <BatteryFull className="h-3.5 w-3.5" />
                <span>Tue 9:41 AM</span>
              </div>
            </div>

            {/* Inner desktop canvas with app window + Freefall overlay */}
            <div className="p-3 sm:p-5 grid grid-cols-1 lg:grid-cols-12 gap-3.5 items-stretch">
              {/* Left Window: macOS Directory / Mail App */}
              <div className="lg:col-span-8 relative rounded-xl bg-white/95 border border-slate-200/80 shadow-lg overflow-hidden flex flex-col">
                {/* Window titlebar */}
                <div className="flex items-center justify-between px-3.5 py-2.5 border-b border-slate-100 bg-slate-50/80">
                  <div className="flex items-center gap-1.5">
                    <span className="h-2.5 w-2.5 rounded-full bg-[#FF5F56]" />
                    <span className="h-2.5 w-2.5 rounded-full bg-[#FFBD2E]" />
                    <span className="h-2.5 w-2.5 rounded-full bg-[#27C93F]" />
                  </div>
                  <div className="flex items-center gap-2 rounded-lg bg-white border border-slate-200/80 px-3 py-1 text-[11px] text-slate-500 w-48 sm:w-64">
                    <Search className="h-3 w-3 text-slate-400" />
                    <span className="text-slate-800 font-medium">Jev</span>
                    <span className="ml-auto text-[10px] text-slate-400">
                      ⌘F
                    </span>
                  </div>
                  <div className="w-10" />
                </div>

                {/* Window body */}
                <div className="grid grid-cols-12 flex-1 min-h-[250px]">
                  {/* Sidebar */}
                  <div className="hidden sm:flex col-span-4 border-r border-slate-100 bg-slate-50/50 p-2.5 flex-col gap-1 text-[11.5px]">
                    <div className="px-2 py-1 text-[10px] font-semibold uppercase tracking-wider text-slate-400">
                      Workspace
                    </div>
                    <div className="flex items-center gap-2 rounded-lg bg-sky-500/10 text-sky-700 font-semibold px-2.5 py-1.5">
                      <Users className="h-3.5 w-3.5" />
                      <span>Directory</span>
                      <span className="ml-auto text-[10px]">48</span>
                    </div>
                    <div className="flex items-center gap-2 rounded-lg text-slate-600 px-2.5 py-1.5">
                      <Inbox className="h-3.5 w-3.5 text-slate-400" />
                      <span>Inbox</span>
                    </div>
                    <div className="flex items-center gap-2 rounded-lg text-slate-600 px-2.5 py-1.5">
                      <Star className="h-3.5 w-3.5 text-slate-400" />
                      <span>Starred</span>
                    </div>
                    <div className="flex items-center gap-2 rounded-lg text-slate-600 px-2.5 py-1.5">
                      <Send className="h-3.5 w-3.5 text-slate-400" />
                      <span>Sent</span>
                    </div>
                    <div className="flex items-center gap-2 rounded-lg text-slate-600 px-2.5 py-1.5">
                      <Folder className="h-3.5 w-3.5 text-slate-400" />
                      <span>Shared</span>
                    </div>
                  </div>

                  {/* List */}
                  <div className="col-span-12 sm:col-span-8 divide-y divide-slate-100 p-2">
                    {DIRECTORY_ROWS.map((row) => (
                      <div
                        key={row.name}
                        className={`flex items-center gap-3 rounded-lg px-2.5 py-2 transition-colors ${
                          row.selected
                            ? "bg-[#FFF4F0] ring-1 ring-[#FF5A36]/25"
                            : "hover:bg-slate-50"
                        }`}
                      >
                        <div
                          className={`flex h-7 w-7 shrink-0 items-center justify-center rounded-full text-[10px] font-bold ${row.color}`}
                        >
                          {row.initials}
                        </div>
                        <div className="min-w-0 flex-1">
                          <div className="flex items-center justify-between gap-2">
                            <p className="truncate text-[12px] font-semibold text-slate-900">
                              {row.name}
                            </p>
                            <span className="text-[10px] text-slate-400">
                              {row.time}
                            </span>
                          </div>
                          <p className="truncate text-[11px] text-slate-500">
                            {row.role}
                          </p>
                        </div>
                        {row.selected && (
                          <ChevronRight className="h-3.5 w-3.5 text-[#FF5A36] shrink-0" />
                        )}
                      </div>
                    ))}
                  </div>
                </div>

                {/* Floating Freefall listening pill anchored at bottom */}
                <div className="border-t border-slate-100 bg-slate-50/70 px-3 py-2 flex items-center justify-center">
                  <div className="inline-flex items-center gap-2 rounded-full bg-white px-3.5 py-1 shadow-sm border border-slate-200/80 text-[11.5px] font-medium text-slate-700">
                    <FreefallDroplet size={16} />
                    <span>&ldquo;Find Jev in Directory&rdquo;</span>
                    <span className="inline-flex h-1.5 w-1.5 rounded-full bg-[#FF5A36]" />
                  </div>
                </div>
              </div>

              {/* Right Panel: Freefall Inspector / Live Plan */}
              <div className="lg:col-span-4 rounded-xl bg-white/95 border border-slate-200/80 shadow-lg p-3.5 flex flex-col justify-between">
                <div>
                  <div className="flex items-center justify-between pb-2.5 border-b border-slate-100">
                    <div className="flex items-center gap-2">
                      <FreefallDroplet size={18} />
                      <span className="text-[12px] font-bold text-slate-900">
                        TheZero Agent
                      </span>
                    </div>
                    <span className="rounded-full bg-emerald-50 border border-emerald-200/80 px-2 py-0.5 text-[10px] font-semibold text-emerald-700">
                      Guide Mode
                    </span>
                  </div>

                  {/* Mini tabs */}
                  <div className="mt-3 grid grid-cols-3 rounded-lg bg-slate-100 p-0.5 text-[11px] font-medium text-slate-500">
                    <div className="rounded-md bg-white py-1 text-center text-slate-900 shadow-xs">
                      Plan
                    </div>
                    <div className="py-1 text-center">Actions</div>
                    <div className="py-1 text-center">Context</div>
                  </div>

                  {/* Checklist */}
                  <div className="mt-3.5 space-y-2">
                    <div className="flex items-center gap-1.5 text-[10.5px] font-semibold uppercase tracking-wider text-slate-400">
                      <Sparkles className="h-3 w-3 text-[#FF5A36]" />
                      <span>Execution Steps</span>
                    </div>
                    {AGENT_STEPS.map((step, idx) => (
                      <div
                        key={step.label}
                        className={`flex items-center gap-2.5 rounded-lg border px-2.5 py-2 text-[11.5px] ${
                          step.done
                            ? "border-slate-100 bg-slate-50/70 text-slate-700"
                            : "border-[#FF5A36]/30 bg-[#FFF5F2] text-slate-900 font-medium"
                        }`}
                      >
                        <span
                          className={`flex h-4 w-4 shrink-0 items-center justify-center rounded-full text-[9px] font-bold ${
                            step.done
                              ? "bg-emerald-500 text-white"
                              : "bg-[#FF5A36] text-white"
                          }`}
                        >
                          {step.done ? <Check className="h-2.5 w-2.5" /> : idx + 1}
                        </span>
                        <span className="truncate">{step.label}</span>
                      </div>
                    ))}
                  </div>
                </div>

                {/* Bottom quick voice bar */}
                <div className="mt-4 pt-3 border-t border-slate-100 flex items-center justify-between text-[11px] text-slate-500">
                  <span className="inline-flex items-center gap-1.5">
                    <Mic className="h-3.5 w-3.5 text-[#FF5A36]" />
                    <span>Esc ×2 to halt</span>
                  </span>
                  <span className="inline-flex items-center gap-1 font-mono text-[10.5px] text-slate-400">
                    <Mail className="h-3 w-3" />
                    <span>0.42s</span>
                  </span>
                </div>
              </div>
            </div>

            {/* Subtle bottom dock bar */}
            <div className="flex items-center justify-center pb-2.5 pt-0.5">
              <div className="inline-flex items-center gap-2 rounded-full bg-white/65 border border-white/80 px-3.5 py-1 shadow-sm">
                <span className="h-2 w-2 rounded-full bg-slate-400/70" />
                <span className="h-2 w-2 rounded-full bg-sky-500/80" />
                <span className="h-2.5 w-2.5 rounded-full bg-[#FF5A36]" />
                <span className="h-2 w-2 rounded-full bg-amber-400/80" />
                <span className="h-2 w-2 rounded-full bg-emerald-500/80" />
              </div>
            </div>
          </div>
        </div>
      </div>
    </section>
  );
}
