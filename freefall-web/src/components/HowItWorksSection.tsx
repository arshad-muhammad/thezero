import React from "react";
import { CheckCircle2, Command, Mic, Play } from "lucide-react";
import { FreefallDroplet } from "./FreefallMark";

export function HowItWorksSection() {
  return (
    <section id="how-it-works" className="py-16 sm:py-22 px-4 sm:px-6">
      <div className="mx-auto max-w-[1120px]">
        {/* Header */}
        <div className="mx-auto max-w-2xl text-center">
          <p className="text-[11px] font-semibold uppercase tracking-[0.14em] text-slate-400">
            How it works
          </p>
          <h2 className="mt-2.5 text-[30px] sm:text-[42px] font-extrabold tracking-[-0.03em] leading-[1.1] text-[#0B1221]">
            From your voice to
            <br />a click in four steps.
          </h2>
          <p className="mt-3.5 text-[14.5px] sm:text-[15.5px] leading-relaxed text-slate-500">
            Hold your shortcut, speak naturally, and let TheZero observe your
            screen, plan every action line by line, and execute safely.
          </p>
          <div className="mt-5">
            <a
              href="#states"
              className="inline-flex items-center gap-2 rounded-full bg-[#0B1221] px-4.5 py-2 text-[12.5px] font-semibold text-white shadow-sm hover:bg-[#17233D] transition-colors"
            >
              <Play className="h-3 w-3 fill-current" />
              <span>See live states</span>
            </a>
          </div>
        </div>

        {/* 4-card tray */}
        <div className="mt-10 rounded-[28px] bg-[#F4F5F7] border border-slate-200/70 p-3.5 sm:p-5 grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-4 gap-3.5">
          {/* Card 1: Talk */}
          <div className="rounded-2xl bg-white border border-slate-200/70 p-4 flex flex-col justify-between shadow-xs min-h-[340px]">
            <div>
              <span className="text-[11px] font-semibold text-[#FF5A36]">
                01
              </span>
              <h3 className="mt-1 text-[17px] font-bold tracking-tight text-[#0B1221]">
                Talk
              </h3>
              <p className="mt-1.5 text-[12.5px] leading-relaxed text-slate-500">
                Hold your push-to-talk key and ask for anything in plain speech
                or text.
              </p>

              <ul className="mt-4 space-y-2 text-[12px] text-slate-600">
                <li className="flex items-center gap-2">
                  <Command className="h-3.5 w-3.5 text-slate-400 shrink-0" />
                  <span>Global macOS hotkey</span>
                </li>
                <li className="flex items-center gap-2">
                  <Mic className="h-3.5 w-3.5 text-slate-400 shrink-0" />
                  <span>Streams while speaking</span>
                </li>
                <li className="flex items-center gap-2">
                  <CheckCircle2 className="h-3.5 w-3.5 text-slate-400 shrink-0" />
                  <span>Natural corrections</span>
                </li>
              </ul>
            </div>

            <div className="mt-6 rounded-xl bg-gradient-to-br from-[#A6C0EB] via-[#C7D4F0] to-[#F5C5AA] p-3">
              <div className="rounded-lg bg-white/95 px-3 py-2 shadow-sm flex items-center gap-2">
                <FreefallDroplet size={18} />
                <span className="text-[11px] font-medium text-slate-700 truncate">
                  &ldquo;Find Jev in Directory&rdquo;
                </span>
              </div>
            </div>
          </div>

          {/* Card 2: Look */}
          <div className="rounded-2xl bg-white border border-slate-200/70 p-4 flex flex-col justify-between shadow-xs min-h-[340px] overflow-hidden">
            <div>
              <span className="text-[11px] font-semibold text-[#FF5A36]">
                02
              </span>
              <h3 className="mt-1 text-[17px] font-bold tracking-tight text-[#0B1221]">
                Look
              </h3>
              <p className="mt-1.5 text-[12.5px] leading-relaxed text-slate-500">
                Reads your active display and accessibility tree locally to see
                buttons, inputs, and layout context.
              </p>
            </div>

            <div className="relative mt-6 h-36 rounded-xl bg-gradient-to-t from-[#E8ECFA] via-[#F2F4FC] to-white border border-slate-100 flex items-center justify-center overflow-hidden">
              <div className="absolute -bottom-6 -left-6 h-24 w-24 rounded-full bg-[#B9C8F2]/45 blur-xl" />
              <div className="absolute -bottom-6 -right-4 h-24 w-24 rounded-full bg-[#F7C7B2]/45 blur-xl" />
              <FreefallDroplet size={58} variant="pink" />
            </div>
          </div>

          {/* Card 3: Plan */}
          <div className="rounded-2xl bg-white border border-slate-200/70 p-4 flex flex-col justify-between shadow-xs min-h-[340px] overflow-hidden">
            <div>
              <span className="text-[11px] font-semibold text-[#FF5A36]">
                03
              </span>
              <h3 className="mt-1 text-[17px] font-bold tracking-tight text-[#0B1221]">
                Plan
              </h3>
              <p className="mt-1.5 text-[12.5px] leading-relaxed text-slate-500">
                Your chosen model breaks the goal into crisp steps before a
                single cursor movement happens.
              </p>
            </div>

            <div className="relative mt-6 h-36 rounded-xl bg-gradient-to-t from-[#FCE5D8] via-[#FDF1EA] to-white border border-slate-100 flex items-center justify-center overflow-hidden">
              <div className="absolute -bottom-6 -left-4 h-24 w-24 rounded-full bg-[#F7B99B]/45 blur-xl" />
              <div className="absolute -bottom-4 -right-6 h-24 w-24 rounded-full bg-[#C3CEEE]/45 blur-xl" />
              <FreefallDroplet size={58} variant="red" />
            </div>
          </div>

          {/* Card 4: Act safely */}
          <div className="rounded-2xl bg-white border border-slate-200/70 p-4 flex flex-col justify-between shadow-xs min-h-[340px] overflow-hidden">
            <div>
              <span className="text-[11px] font-semibold text-[#FF5A36]">
                04
              </span>
              <h3 className="mt-1 text-[17px] font-bold tracking-tight text-[#0B1221]">
                Act safely
              </h3>
              <p className="mt-1.5 text-[12.5px] leading-relaxed text-slate-500">
                Executes verified clicks and keystrokes while guarding
                destructive actions and honoring Esc ×2.
              </p>
            </div>

            <div className="relative mt-6 h-36 rounded-xl bg-gradient-to-t from-[#EBF1FA] via-[#FDF5E7] to-white border border-slate-100 flex items-center justify-center overflow-hidden">
              <div className="absolute -bottom-6 -left-6 h-24 w-24 rounded-full bg-[#B9C8F2]/40 blur-xl" />
              <div className="absolute -bottom-6 -right-4 h-24 w-24 rounded-full bg-[#F8CF8E]/45 blur-xl" />
              <FreefallDroplet size={58} variant="amber" />
            </div>
          </div>
        </div>
      </div>
    </section>
  );
}
