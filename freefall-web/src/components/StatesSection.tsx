"use client";

import React, { useState } from "react";
import {
  CheckCircle2,
  Eye,
  Hand,
  Mic,
  MousePointerClick,
  OctagonX,
  Sparkles,
} from "lucide-react";
import { FreefallDroplet } from "./FreefallMark";

const STATES = [
  {
    id: "listening",
    title: "Listening",
    description: "Capturing your voice input live while streaming partial transcripts.",
    pill: "Listening for command...",
    icon: Mic,
    variant: "red" as const,
  },
  {
    id: "reading",
    title: "Reading screen",
    description: "Inspecting the active window and macOS accessibility hierarchy.",
    pill: "Reading active window...",
    icon: Eye,
    variant: "pink" as const,
  },
  {
    id: "planning",
    title: "Planning",
    description: "Breaking your instruction into deterministic UI steps.",
    pill: "Planning 4 actions...",
    icon: Sparkles,
    variant: "red" as const,
  },
  {
    id: "acting",
    title: "Acting",
    description: "Moving the cursor, clicking targets, and typing cleanly.",
    pill: "Clicking Directory search...",
    icon: MousePointerClick,
    variant: "red" as const,
  },
  {
    id: "confirming",
    title: "Confirming",
    description: "Pausing automatically before sensitive deletes, sends, or purchases.",
    pill: "Awaiting confirmation...",
    icon: Hand,
    variant: "amber" as const,
  },
  {
    id: "complete",
    title: "Done",
    description: "Verifying the goal succeeded and returning control to you.",
    pill: "Completed in 1.4s",
    icon: CheckCircle2,
    variant: "red" as const,
  },
  {
    id: "halted",
    title: "Instant stop",
    description: "Double-tap Esc anywhere to freeze every pending action immediately.",
    pill: "Halted via Esc ×2",
    icon: OctagonX,
    variant: "amber" as const,
  },
];

export function StatesSection() {
  const [activeId, setActiveId] = useState(STATES[0].id);
  const activeState = STATES.find((s) => s.id === activeId) ?? STATES[0];
  const ActiveIcon = activeState.icon;

  return (
    <section id="states" className="py-16 sm:py-22 px-4 sm:px-6">
      <div className="mx-auto max-w-[1040px]">
        <div className="mx-auto max-w-xl text-center">
          <p className="text-[11px] font-semibold uppercase tracking-[0.14em] text-slate-400">
            Live transparency
          </p>
          <h2 className="mt-2.5 text-[30px] sm:text-[40px] font-extrabold tracking-[-0.03em] leading-[1.1] text-[#0B1221]">
            Always know what it&apos;s doing.
          </h2>
          <p className="mt-3 text-[14.5px] sm:text-[15.5px] leading-relaxed text-slate-500">
            TheZero surfaces every stage of its loop right in view—never a
            black box guessing behind your back.
          </p>
        </div>

        <div className="mt-11 grid grid-cols-1 md:grid-cols-12 gap-7 items-center">
          {/* Left visual preview card */}
          <div className="md:col-span-6">
            <div className="relative aspect-[4/3.6] w-full rounded-[26px] bg-gradient-to-br from-[#A6C0EA] via-[#CFD5EB] to-[#F7C6AB] p-6 flex flex-col items-center justify-center shadow-[0_20px_60px_-20px_rgba(15,23,42,0.16)] overflow-hidden">
              {/* Soft radial pulse behind orb */}
              <div className="relative flex items-center justify-center">
                <span className="absolute h-36 w-36 rounded-full border border-white/60 animate-pulse-ring" />
                <span className="absolute h-28 w-28 rounded-full bg-white/30 blur-xl" />
                <FreefallDroplet
                  size={104}
                  variant={activeState.variant}
                  className="relative transition-transform duration-300 scale-100"
                />
              </div>

              {/* Floating state status pill */}
              <div className="absolute bottom-5 left-1/2 -translate-x-1/2 inline-flex items-center gap-2 rounded-full bg-white/95 backdrop-blur px-4 py-1.5 shadow-md border border-white text-[12px] font-semibold text-slate-800 whitespace-nowrap">
                <ActiveIcon className="h-3.5 w-3.5 text-[#FF5A36]" />
                <span>{activeState.pill}</span>
              </div>
            </div>
          </div>

          {/* Right interactive state list */}
          <div className="md:col-span-6 space-y-1.5">
            {STATES.map((item) => {
              const Icon = item.icon;
              const isActive = item.id === activeId;

              return (
                <button
                  key={item.id}
                  type="button"
                  onClick={() => setActiveId(item.id)}
                  className={`w-full text-left flex items-start gap-3.5 rounded-xl px-4 py-3 transition-all cursor-pointer ${
                    isActive
                      ? "bg-white shadow-[0_8px_28px_-8px_rgba(15,23,42,0.1)] ring-1 ring-slate-200/80"
                      : "hover:bg-slate-50"
                  }`}
                >
                  <span
                    className={`mt-0.5 flex h-7 w-7 shrink-0 items-center justify-center rounded-full transition-colors ${
                      isActive
                        ? "bg-[#FF5A36] text-white"
                        : "bg-[#FFF1ED] text-[#FF5A36]"
                    }`}
                  >
                    <Icon className="h-3.5 w-3.5" />
                  </span>
                  <div className="min-w-0">
                    <p className="text-[13.5px] font-bold text-[#0B1221]">
                      {item.title}
                    </p>
                    <p className="mt-0.5 text-[12px] leading-snug text-slate-500">
                      {item.description}
                    </p>
                  </div>
                </button>
              );
            })}
          </div>
        </div>
      </div>
    </section>
  );
}
