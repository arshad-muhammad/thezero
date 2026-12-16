import React from "react";
import {
  Check,
  Code2,
  Cpu,
  DollarSign,
  Globe,
  Layers,
  Lock,
  Monitor,
  OctagonX,
  ShieldCheck,
  Sparkles,
} from "lucide-react";
import { FreefallDroplet } from "./FreefallMark";

const BENCHMARKS = [
  { label: "Voice capture", value: "0.3s", width: "24%", barClass: "bg-[#9BB6E8]" },
  { label: "Screen parse", value: "0.7s", width: "42%", barClass: "bg-[#8AA9E3]" },
  { label: "Action plan", value: "1.2s", width: "62%", barClass: "bg-[#6C93DC]" },
  { label: "Verified click", value: "1.8s", width: "86%", barClass: "bg-[#4A78D2]" },
];

const COMPARISON_ROWS = [
  {
    feature: "Model choice",
    icon: Cpu,
    freefall: "Any model (OpenAI, Claude, Gemini, Ollama, vLLM)",
    skydive: "Locked to proprietary ecosystem",
  },
  {
    feature: "Pricing",
    icon: DollarSign,
    freefall: "Free forever (bring your own key or local)",
    skydive: "Paid subscription tier required",
  },
  {
    feature: "Open source",
    icon: Code2,
    freefall: "MIT Licensed · Full source on GitHub",
    skydive: "Closed source",
  },
  {
    feature: "Offline / local",
    icon: Lock,
    freefall: "Yes — Ollama, LM Studio, local Whisper",
    skydive: "Cloud connection required",
  },
  {
    feature: "Autonomy modes",
    icon: Layers,
    freefall: "Guide, Dry-run, Background, and Drive",
    skydive: "Automatic execution only",
  },
  {
    feature: "Safety checks",
    icon: ShieldCheck,
    freefall: "Prompts before deletes, sends, or purchases",
    skydive: "Basic confirmation prompts",
  },
  {
    feature: "Kill switch",
    icon: OctagonX,
    freefall: "Global Esc ×2 instant hardware halt",
    skydive: "UI pause button",
  },
  {
    feature: "Privacy & telemetry",
    icon: Globe,
    freefall: "Zero telemetry · Local screen processing",
    skydive: "Cloud session logging",
  },
  {
    feature: "Platform",
    icon: Monitor,
    freefall: "Windows 10/11 & macOS 14+ (Apple Silicon)",
    skydive: "Single vendor platform",
  },
  {
    feature: "Customization",
    icon: Sparkles,
    freefall: "Custom hotkeys, prompts, and providers",
    skydive: "Fixed defaults",
  },
];

export function CompareSection() {
  return (
    <section id="compare" className="py-18 sm:py-24 px-4 sm:px-6 bg-white">
      <div className="mx-auto max-w-[1040px]">
        {/* Top 2-column header + benchmark chart */}
        <div className="grid grid-cols-1 lg:grid-cols-12 gap-8 items-center">
          <div className="lg:col-span-5">
            <p className="text-[11px] font-semibold uppercase tracking-[0.14em] text-slate-400">
              Compare
            </p>
            <h2 className="mt-2.5 text-[30px] sm:text-[40px] font-extrabold tracking-[-0.03em] leading-[1.08] text-[#0B1221]">
              Built to stay
              <br />
              open &amp; fast.
            </h2>
            <p className="mt-3.5 text-[14.5px] leading-relaxed text-slate-500">
              TheZero streams reasoning while you finish your sentence—giving
              you proprietary-grade speed without locking down your keys or data.
            </p>
          </div>

          <div className="lg:col-span-7">
            <div className="rounded-2xl border border-slate-200/80 bg-white p-5 sm:p-6 shadow-[0_12px_40px_-16px_rgba(15,23,42,0.1)]">
              <div className="flex items-center justify-between pb-4 border-b border-slate-100">
                <span className="text-[12.5px] font-bold text-[#0B1221]">
                  Typical action latency breakdown
                </span>
                <span className="text-[11px] font-medium text-slate-400">
                  Apple M3 · Local + Cloud
                </span>
              </div>

              <div className="mt-4 space-y-3">
                {BENCHMARKS.map((row) => (
                  <div
                    key={row.label}
                    className="grid grid-cols-12 items-center gap-3 text-[12px]"
                  >
                    <span className="col-span-4 sm:col-span-3 font-medium text-slate-600 truncate">
                      {row.label}
                    </span>
                    <div className="col-span-6 sm:col-span-7 h-5 rounded-md bg-slate-100 overflow-hidden flex items-center">
                      <div
                        className={`h-full rounded-md ${row.barClass}`}
                        style={{ width: row.width }}
                      />
                    </div>
                    <span className="col-span-2 text-right font-mono text-[11.5px] font-semibold text-slate-800">
                      {row.value}
                    </span>
                  </div>
                ))}
              </div>

              <p className="mt-4 pt-3 border-t border-slate-100 text-[11px] text-slate-400">
                Measured on macOS 15 using live accessibility tree inspection
                and streaming action planning.
              </p>
            </div>
          </div>
        </div>

        {/* Comparison Matrix Table */}
        <div className="mt-14 overflow-x-auto">
          <div className="min-w-[660px] grid grid-cols-12 items-stretch">
            {/* Header Row */}
            <div className="col-span-4 px-4 py-4 flex items-end text-[11.5px] font-semibold uppercase tracking-wider text-slate-400">
              Capability
            </div>
            <div className="col-span-4 rounded-t-2xl bg-white border-t border-x border-slate-200/90 shadow-[0_-8px_28px_-12px_rgba(15,23,42,0.08)] px-5 py-4 flex items-center justify-between">
              <span className="inline-flex items-center gap-2 font-bold text-[14px] text-[#0B1221]">
                <FreefallDroplet size={20} />
                <span>TheZero</span>
              </span>
              <span className="rounded-full bg-[#FFF2EE] px-2 py-0.5 text-[10px] font-bold text-[#FF5A36]">
                MIT
              </span>
            </div>
            <div className="col-span-4 px-5 py-4 flex items-center gap-2 text-[14px] font-bold text-slate-500">
              <span className="inline-flex h-5 w-5 items-center justify-center rounded-full bg-slate-100 text-slate-600 text-[10px] font-extrabold">
                C
              </span>
              <span>Cloud-only agents</span>
            </div>

            {/* Data Rows */}
            {COMPARISON_ROWS.map((row, idx) => {
              const Icon = row.icon;
              const isLast = idx === COMPARISON_ROWS.length - 1;
              return (
                <React.Fragment key={row.feature}>
                  <div
                    className={`col-span-4 px-4 py-3.5 border-t border-slate-100 flex items-center gap-2.5 text-[12.5px] font-medium text-slate-700 ${
                      isLast ? "border-b" : ""
                    }`}
                  >
                    <Icon className="h-3.5 w-3.5 text-slate-400 shrink-0" />
                    <span>{row.feature}</span>
                  </div>

                  <div
                    className={`col-span-4 bg-white border-x border-t border-slate-200/90 px-5 py-3.5 flex items-center gap-2 text-[12.5px] font-semibold text-[#0B1221] shadow-[0_12px_30px_-20px_rgba(15,23,42,0.12)] ${
                      isLast ? "rounded-b-2xl border-b" : ""
                    }`}
                  >
                    <Check className="h-3.5 w-3.5 text-[#FF5A36] shrink-0" />
                    <span>{row.freefall}</span>
                  </div>

                  <div
                    className={`col-span-4 px-5 py-3.5 border-t border-slate-100 flex items-center text-[12.5px] text-slate-500 ${
                      isLast ? "border-b" : ""
                    }`}
                  >
                    <span>{row.skydive}</span>
                  </div>
                </React.Fragment>
              );
            })}
          </div>
        </div>
      </div>
    </section>
  );
}
