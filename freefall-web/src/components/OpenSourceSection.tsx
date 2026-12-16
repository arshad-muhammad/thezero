import React from "react";
import {
  BookOpen,
  GitBranch,
  KeyRound,
  Lock,
  Scale,
  Star,
} from "lucide-react";

const HIGHLIGHTS = [
  {
    icon: Scale,
    title: "MIT Licensed",
    description:
      "Inspect every line, fork freely, or adapt TheZero inside your team's workflow with zero licensing traps.",
  },
  {
    icon: Lock,
    title: "Zero telemetry",
    description:
      "Screenshots and accessibility trees stay on your Mac unless sent directly to the model provider you configured.",
  },
  {
    icon: KeyRound,
    title: "Bring your own keys",
    description:
      "Swap between frontier cloud models and local Ollama weights anytime without changing your shortcuts.",
  },
];

export function OpenSourceSection() {
  return (
    <section id="open-source" className="py-10 sm:py-14 px-4 sm:px-6">
      <div className="relative mx-auto max-w-[1080px] overflow-hidden rounded-[28px] border border-slate-200/70 shadow-[0_24px_70px_-24px_rgba(15,23,42,0.18)]">
        {/* Background sky & clouds */}
        <div
          aria-hidden="true"
          className="absolute inset-0 bg-cover bg-bottom"
          style={{ backgroundImage: "url('/images/sunset-clouds.jpg')" }}
        />
        <div
          aria-hidden="true"
          className="absolute inset-0 bg-gradient-to-b from-[#9EB8E8]/90 via-[#B6C5EC]/68 to-[#F5C7AA]/40"
        />

        <div className="relative z-10 p-6 sm:p-10 md:p-12">
          {/* Top 2-column area */}
          <div className="grid grid-cols-1 lg:grid-cols-12 gap-8 items-center">
            <div className="lg:col-span-5">
              <p className="text-[11px] font-semibold uppercase tracking-[0.14em] text-[#0B1221]/60">
                Open source
              </p>
              <h2 className="mt-2.5 text-[30px] sm:text-[38px] font-extrabold tracking-[-0.03em] leading-[1.08] text-[#0B1221]">
                Built in the open.
              </h2>
              <p className="mt-3 text-[14.5px] leading-relaxed text-[#0B1221]/80">
                Every prompt, safety check, and accessibility hook lives out in
                the open on GitHub. Audit the code or contribute a provider in
                minutes.
              </p>

              <div className="mt-6 flex flex-wrap items-center gap-2.5">
                <a
                  href="https://github.com/walidboulanouar/freefall"
                  target="_blank"
                  rel="noreferrer"
                  className="inline-flex items-center gap-2 rounded-full bg-[#0B1221] px-4 py-2 text-[12.5px] font-semibold text-white shadow-sm hover:bg-[#17233D] transition-colors"
                >
                  <Star className="h-3.5 w-3.5" />
                  <span>Star on GitHub</span>
                </a>
                <a
                  href="#install"
                  className="inline-flex items-center gap-2 rounded-full bg-white/95 px-4 py-2 text-[12.5px] font-semibold text-[#0B1221] shadow-sm hover:bg-white transition-colors"
                >
                  <BookOpen className="h-3.5 w-3.5" />
                  <span>Read docs</span>
                </a>
              </div>
            </div>

            {/* GitHub Repository Card Mockup */}
            <div className="lg:col-span-7">
              <div className="rounded-2xl bg-white/96 border border-white shadow-xl overflow-hidden">
                {/* Browser header */}
                <div className="flex items-center justify-between px-4 py-2.5 border-b border-slate-100 bg-slate-50/90">
                  <div className="flex items-center gap-1.5">
                    <span className="h-2.5 w-2.5 rounded-full bg-[#FF5F56]" />
                    <span className="h-2.5 w-2.5 rounded-full bg-[#FFBD2E]" />
                    <span className="h-2.5 w-2.5 rounded-full bg-[#27C93F]" />
                  </div>
                  <div className="rounded-md bg-white border border-slate-200/80 px-3 py-0.5 text-[11px] font-mono text-slate-500">
                    github.com/walidboulanouar/freefall
                  </div>
                  <div className="w-8" />
                </div>

                {/* Repo body */}
                <div className="p-4 sm:p-5">
                  <div className="flex items-center justify-between">
                    <div className="flex items-center gap-2">
                      <GitBranch className="h-4 w-4 text-slate-500" />
                      <span className="text-[13px] font-bold text-[#0B1221]">
                        walidboulanouar / freefall
                      </span>
                      <span className="rounded-full border border-slate-200 px-2 py-0.5 text-[10px] font-semibold text-slate-500">
                        Public
                      </span>
                    </div>
                    <span className="rounded-md bg-slate-100 px-2.5 py-1 text-[11px] font-semibold text-slate-700">
                      MIT License
                    </span>
                  </div>

                  <div className="mt-4 rounded-xl border border-slate-100 divide-y divide-slate-100 text-[11.5px]">
                    {[
                      { name: "Sources/FreefallCore", msg: "Streaming voice + accessibility tree", time: "2h ago" },
                      { name: "Sources/Providers", msg: "Add OpenRouter & local Ollama adapter", time: "1d ago" },
                      { name: "Sources/SafetyGuard", msg: "Confirm destructive UI actions + Esc×2", time: "3d ago" },
                      { name: "README.md", msg: "Quickstart & Homebrew cask formula", time: "4d ago" },
                    ].map((file) => (
                      <div
                        key={file.name}
                        className="flex items-center justify-between gap-3 px-3 py-2"
                      >
                        <span className="font-mono font-medium text-slate-800 truncate">
                          {file.name}
                        </span>
                        <span className="hidden sm:inline text-slate-400 truncate">
                          {file.msg}
                        </span>
                        <span className="text-slate-400 shrink-0 text-[10.5px]">
                          {file.time}
                        </span>
                      </div>
                    ))}
                  </div>

                  {/* Language bar */}
                  <div className="mt-4">
                    <div className="h-2 w-full rounded-full overflow-hidden flex bg-slate-100">
                      <div className="h-full bg-[#FF5A36]" style={{ width: "64%" }} />
                      <div className="h-full bg-[#3B82F6]" style={{ width: "24%" }} />
                      <div className="h-full bg-[#F59E0B]" style={{ width: "12%" }} />
                    </div>
                    <div className="mt-2 flex items-center gap-4 text-[10.5px] font-medium text-slate-500">
                      <span className="inline-flex items-center gap-1.5">
                        <span className="h-2 w-2 rounded-full bg-[#FF5A36]" />
                        Swift 64%
                      </span>
                      <span className="inline-flex items-center gap-1.5">
                        <span className="h-2 w-2 rounded-full bg-[#3B82F6]" />
                        TypeScript 24%
                      </span>
                      <span className="inline-flex items-center gap-1.5">
                        <span className="h-2 w-2 rounded-full bg-[#F59E0B]" />
                        Shell 12%
                      </span>
                    </div>
                  </div>
                </div>
              </div>
            </div>
          </div>

          {/* Bottom 3 white feature cards */}
          <div className="mt-8 grid grid-cols-1 md:grid-cols-3 gap-4">
            {HIGHLIGHTS.map((item) => {
              const Icon = item.icon;
              return (
                <div
                  key={item.title}
                  className="rounded-2xl bg-white/94 backdrop-blur border border-white p-5 shadow-md"
                >
                  <div className="flex items-center justify-between">
                    <span className="flex h-8 w-8 items-center justify-center rounded-lg bg-[#FFF2EE] text-[#FF5A36]">
                      <Icon className="h-4 w-4" />
                    </span>
                    <span className="h-2 w-2 rounded-full bg-slate-200" />
                  </div>
                  <h3 className="mt-3.5 text-[14.5px] font-bold text-[#0B1221]">
                    {item.title}
                  </h3>
                  <p className="mt-1.5 text-[12.5px] leading-relaxed text-slate-500">
                    {item.description}
                  </p>
                </div>
              );
            })}
          </div>
        </div>
      </div>
    </section>
  );
}
