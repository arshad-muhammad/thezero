"use client";

import React, { useState } from "react";
import {
  Compass,
  FileText,
  FlaskConical,
  Keyboard,
  Layers,
  Mic,
  Navigation,
  Search,
} from "lucide-react";
import { FreefallDroplet } from "./FreefallMark";

const CAPABILITIES = [
  {
    id: "guide",
    title: "Guide mode",
    description:
      "Highlights the exact button or menu item on screen so you stay in full manual control while learning any workflow.",
    prompt: '"Show me where export settings live"',
    status: "Highlighting Export button",
    icon: Compass,
  },
  {
    id: "dry-run",
    title: "Dry-run preview",
    description:
      "Simulates every planned click and keystroke on an overlay without touching your actual apps.",
    prompt: '"Preview archiving unread newsletters"',
    status: "3 simulated clicks ready",
    icon: FlaskConical,
  },
  {
    id: "drive",
    title: "Drive mode",
    description:
      "Hands-free execution across macOS apps with live step verification and instant double-Esc override.",
    prompt: '"Reply to Maya with the Q4 deck link"',
    status: "Drafting reply in Mail",
    icon: Navigation,
  },
  {
    id: "background",
    title: "Background tasks",
    description:
      "Runs multi-step workspace routines without stealing focus from your primary window.",
    prompt: '"Gather PDF invoices from Downloads"',
    status: "Organizing 6 files",
    icon: Layers,
  },
  {
    id: "forms",
    title: "Forms & structured text",
    description:
      "Dictate clean paragraphs, fill web forms, and jump between fields effortlessly by voice.",
    prompt: '"Fill shipping address with studio details"',
    status: "Populating 4 form fields",
    icon: FileText,
  },
  {
    id: "shortcuts",
    title: "Keyboard & menus",
    description:
      "Invoke nested macOS menu commands and custom shortcuts without memorizing key chords.",
    prompt: '"Split view Terminal and Browser"',
    status: "Tiling active windows",
    icon: Keyboard,
  },
];

export function CapabilitiesSection() {
  const [selectedId, setSelectedId] = useState(CAPABILITIES[0].id);
  const selected =
    CAPABILITIES.find((c) => c.id === selectedId) ?? CAPABILITIES[0];

  return (
    <section id="capabilities" className="py-16 sm:py-22 px-4 sm:px-6">
      <div className="mx-auto max-w-[1040px]">
        <div className="mx-auto max-w-xl text-center">
          <p className="text-[11px] font-semibold uppercase tracking-[0.14em] text-slate-400">
            Modes &amp; capabilities
          </p>
          <h2 className="mt-2.5 text-[30px] sm:text-[40px] font-extrabold tracking-[-0.03em] leading-[1.1] text-[#0B1221]">
            What you can tell it to do.
          </h2>
          <p className="mt-3 text-[14.5px] sm:text-[15.5px] leading-relaxed text-slate-500">
            Choose how much autonomy TheZero gets—from pointing out controls to
            running multi-app routines.
          </p>
        </div>

        <div className="mt-11 grid grid-cols-1 md:grid-cols-12 gap-8 items-center">
          {/* Left selectable list */}
          <div className="md:col-span-5 divide-y divide-slate-200/75 border-y border-slate-200/75">
            {CAPABILITIES.map((cap) => {
              const Icon = cap.icon;
              const isOpen = cap.id === selectedId;
              return (
                <button
                  key={cap.id}
                  type="button"
                  onClick={() => setSelectedId(cap.id)}
                  className="w-full py-3.5 text-left transition-colors cursor-pointer group"
                >
                  <div className="flex items-center gap-3">
                    <Icon
                      className={`h-4 w-4 shrink-0 transition-colors ${
                        isOpen
                          ? "text-[#FF5A36]"
                          : "text-slate-400 group-hover:text-slate-700"
                      }`}
                    />
                    <span
                      className={`text-[13.5px] font-semibold transition-colors ${
                        isOpen
                          ? "text-[#0B1221]"
                          : "text-slate-600 group-hover:text-slate-900"
                      }`}
                    >
                      {cap.title}
                    </span>
                  </div>
                  {isOpen && (
                    <p className="mt-2 pl-7 text-[12.5px] leading-relaxed text-slate-500">
                      {cap.description}
                    </p>
                  )}
                </button>
              );
            })}
          </div>

          {/* Right sky-to-peach macOS preview card */}
          <div className="md:col-span-7">
            <div className="relative rounded-[26px] bg-gradient-to-br from-[#9EB8E8] via-[#C3CEF0] to-[#F6C8AE] p-5 sm:p-7 shadow-[0_20px_60px_-20px_rgba(15,23,42,0.16)]">
              {/* Top-left floating pill */}
              <div className="mb-3 inline-flex items-center gap-2 rounded-full bg-white/90 backdrop-blur px-3 py-1 shadow-xs text-[11px] font-semibold text-slate-800">
                <FreefallDroplet size={15} />
                <span>{selected.title}</span>
                <span className="text-slate-400">·</span>
                <span className="text-[#FF5A36]">{selected.status}</span>
              </div>

              {/* Inner macOS window mockup */}
              <div className="rounded-xl bg-white/95 border border-white shadow-lg overflow-hidden">
                <div className="flex items-center justify-between px-3.5 py-2 bg-slate-50 border-b border-slate-100">
                  <div className="flex items-center gap-1.5">
                    <span className="h-2.5 w-2.5 rounded-full bg-[#FF5F56]" />
                    <span className="h-2.5 w-2.5 rounded-full bg-[#FFBD2E]" />
                    <span className="h-2.5 w-2.5 rounded-full bg-[#27C93F]" />
                  </div>
                  <div className="flex items-center gap-1.5 rounded-md bg-white border border-slate-200 px-2.5 py-0.5 text-[10.5px] text-slate-500">
                    <Search className="h-3 w-3 text-slate-400" />
                    <span>Workspace</span>
                  </div>
                  <div className="w-8" />
                </div>

                <div className="p-4 grid grid-cols-12 gap-3 min-h-[210px]">
                  <div className="col-span-4 space-y-1.5 border-r border-slate-100 pr-2.5 text-[11px] text-slate-600">
                    <div className="rounded-md bg-sky-50 text-sky-700 font-semibold px-2.5 py-1.5">
                      All Messages
                    </div>
                    <div className="px-2.5 py-1.5">Invoices</div>
                    <div className="px-2.5 py-1.5">Directory</div>
                    <div className="px-2.5 py-1.5">Settings</div>
                  </div>
                  <div className="col-span-8 space-y-2">
                    {[
                      { title: "Q4 Design Review", sub: "Updated 4m ago", active: true },
                      { title: "Accessibility Audit", sub: "Maya Lin · Shared", active: false },
                      { title: "Release Notes v0.9", sub: "Ready for export", active: false },
                      { title: "Voice Latency Report", sub: "Local Ollama 3.2", active: false },
                    ].map((row) => (
                      <div
                        key={row.title}
                        className={`flex items-center justify-between rounded-lg px-3 py-2 text-[11.5px] ${
                          row.active
                            ? "bg-[#FFF4F0] ring-1 ring-[#FF5A36]/30"
                            : "bg-slate-50/70"
                        }`}
                      >
                        <div>
                          <p className="font-semibold text-slate-800">
                            {row.title}
                          </p>
                          <p className="text-[10.5px] text-slate-500">
                            {row.sub}
                          </p>
                        </div>
                        {row.active && (
                          <span className="rounded-full bg-[#FF5A36] px-2 py-0.5 text-[9.5px] font-bold text-white">
                            Target
                          </span>
                        )}
                      </div>
                    ))}
                  </div>
                </div>
              </div>

              {/* Spoken prompt chip */}
              <div className="mt-3 inline-flex items-center gap-2 rounded-full bg-white/90 px-3 py-1 text-[11px] font-medium text-slate-700 shadow-xs">
                <Mic className="h-3 w-3 text-[#FF5A36]" />
                <span>{selected.prompt}</span>
              </div>
            </div>
          </div>
        </div>
      </div>
    </section>
  );
}
