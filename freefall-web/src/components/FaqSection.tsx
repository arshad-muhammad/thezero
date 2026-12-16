"use client";

import React, { useState } from "react";
import { Minus, Plus } from "lucide-react";

const FAQS = [
  {
    q: "How does TheZero work?",
    a: "Click the floating orb (or hold your shortcut) and say what you want done. TheZero inspects your active screen, sends the context to your chosen model, and executes verified clicks, typing, app launches, or scrolls—starting while you speak.",
  },
  {
    q: "Which AI models can I use?",
    a: "TheZero is completely model-agnostic. Connect Google Gemini, OpenAI, Anthropic Claude, or OpenRouter with your own API key—or run 100% offline using local models via Ollama, LM Studio, or vLLM.",
  },
  {
    q: "What if I want to see what it will click before it acts?",
    a: "Switch to Guide mode to have TheZero highlight the control on your screen while you click manually, or use Dry-run mode to preview every planned step safely without modifying anything.",
  },
  {
    q: "How do I stop TheZero immediately?",
    a: "Press the Escape key twice (Esc ×2) at any moment. TheZero maintains a global hardware interrupt that freezes cursor actions and cancels the current plan immediately.",
  },
  {
    q: "Is my screen data sent to TheZero servers?",
    a: "No. TheZero processes locally and collects zero telemetry. Screen captures and voice go straight from your PC or Mac to whichever local or cloud model endpoint you configured.",
  },
  {
    q: "Does it prevent accidental deletes or purchases?",
    a: "Yes. TheZero's safety guardrail automatically pauses and asks for explicit confirmation before clicking destructive buttons, sending emails, or completing financial checkouts.",
  },
  {
    q: "Which operating systems are supported?",
    a: "TheZero supports Windows 10/11 (Control Center + always-on floating voice overlay) and macOS 14+ on Apple Silicon.",
  },
  {
    q: "Is TheZero free?",
    a: "Yes. TheZero is free and open-source software released under the MIT license. If you run local models via Ollama, there are zero ongoing API costs.",
  },
];

export function FaqSection() {
  const [openIndex, setOpenIndex] = useState<number | null>(0);

  return (
    <section id="faq" className="py-18 sm:py-24 px-4 sm:px-6 bg-white">
      <div className="mx-auto max-w-[1040px] grid grid-cols-1 md:grid-cols-12 gap-10">
        {/* Left heading */}
        <div className="md:col-span-4">
          <p className="text-[11px] font-semibold uppercase tracking-[0.14em] text-slate-400">
            FAQ
          </p>
          <h2 className="mt-2.5 text-[30px] sm:text-[38px] font-extrabold tracking-[-0.03em] leading-[1.08] text-[#0B1221]">
            Questions
            <br />
            answered.
          </h2>
          <p className="mt-3.5 text-[14px] leading-relaxed text-slate-500">
            Everything you need to know about privacy, models, and daily control
            on macOS.
          </p>
        </div>

        {/* Right accordion */}
        <div className="md:col-span-8 divide-y divide-slate-200/80 border-y border-slate-200/80">
          {FAQS.map((item, idx) => {
            const isOpen = openIndex === idx;
            return (
              <div key={item.q} className="py-4">
                <button
                  type="button"
                  onClick={() => setOpenIndex(isOpen ? null : idx)}
                  aria-expanded={isOpen}
                  className="w-full flex items-center justify-between gap-4 text-left cursor-pointer"
                >
                  <span className="text-[14px] sm:text-[14.5px] font-bold text-[#0B1221]">
                    {item.q}
                  </span>
                  <span className="flex h-6 w-6 shrink-0 items-center justify-center rounded-full text-slate-500 hover:bg-slate-100">
                    {isOpen ? (
                      <Minus className="h-3.5 w-3.5" />
                    ) : (
                      <Plus className="h-3.5 w-3.5" />
                    )}
                  </span>
                </button>
                {isOpen && (
                  <p className="mt-2.5 pr-8 text-[13px] leading-relaxed text-slate-500">
                    {item.a}
                  </p>
                )}
              </div>
            );
          })}
        </div>
      </div>
    </section>
  );
}
