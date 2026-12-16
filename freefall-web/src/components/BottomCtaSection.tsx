"use client";

import React, { useState } from "react";
import Link from "next/link";
import { Apple, ArrowUpRight, Check, Copy, Monitor } from "lucide-react";
import { FreefallDroplet } from "./FreefallMark";

function CopyCodeBlock({ code }: { code: string }) {
  const [copied, setCopied] = useState(false);

  const handleCopy = async () => {
    try {
      await navigator.clipboard.writeText(code);
      setCopied(true);
      setTimeout(() => setCopied(false), 1800);
    } catch {
      setCopied(false);
    }
  };

  return (
    <div className="relative rounded-xl bg-[#0B1221] px-3.5 py-3 text-left font-mono text-[11.5px] leading-relaxed text-slate-200 overflow-x-auto">
      <button
        type="button"
        onClick={handleCopy}
        aria-label="Copy command"
        className="absolute right-2.5 top-2.5 inline-flex items-center gap-1 rounded-md bg-white/10 px-2 py-1 text-[10px] font-sans font-semibold text-slate-200 hover:bg-white/20 transition-colors cursor-pointer"
      >
        {copied ? (
          <>
            <Check className="h-3 w-3 text-emerald-400" />
            <span>Copied</span>
          </>
        ) : (
          <>
            <Copy className="h-3 w-3" />
            <span>Copy</span>
          </>
        )}
      </button>
      <pre className="pr-14 whitespace-pre-wrap break-all">{code}</pre>
    </div>
  );
}

export function BottomCtaSection() {
  return (
    <section
      id="install"
      className="relative overflow-hidden py-20 sm:py-24 px-4 sm:px-6"
    >
      {/* Dramatic sky & sunset clouds */}
      <div
        aria-hidden="true"
        className="absolute inset-0 bg-cover bg-bottom"
        style={{ backgroundImage: "url('/images/sunset-clouds.jpg')" }}
      />
      <div
        aria-hidden="true"
        className="absolute inset-0 bg-gradient-to-b from-[#9EB8E8]/85 via-[#BAC8ED]/55 to-[#F4BA9A]/25"
      />

      <div className="relative z-10 mx-auto max-w-[780px] text-center">
        <div className="flex justify-center">
          <FreefallDroplet size={52} />
        </div>
        <h2 className="mt-4 text-[30px] sm:text-[42px] font-extrabold tracking-[-0.03em] leading-[1.1] text-[#0B1221]">
          Your computer, your voice.
        </h2>
        <p className="mt-3 text-[14.5px] sm:text-[15.5px] text-[#0B1221]/80 font-medium">
          Free, open-source, and running in under a minute on Windows &amp; macOS.
        </p>

        {/* Staggered install cards */}
        <div className="mt-10 grid grid-cols-1 sm:grid-cols-2 gap-4 text-left">
          {/* Card 1: Windows Desktop App */}
          <div className="rounded-2xl bg-white/95 backdrop-blur p-5 shadow-[0_20px_50px_-16px_rgba(15,23,42,0.2)] border border-white flex flex-col justify-between">
            <div>
              <p className="text-[12px] font-bold text-[#0B1221]">
                Windows Desktop &amp; Floating Overlay
              </p>
              <div className="mt-3 flex flex-wrap gap-2">
                <Link
                  href="/auth"
                  className="inline-flex items-center gap-2 rounded-full bg-[#FF5A36] px-4 py-2 text-[12px] font-semibold text-white hover:bg-[#E34A1C] transition-colors"
                >
                  <Monitor className="h-3.5 w-3.5" />
                  <span>Create Account &amp; Connect Key</span>
                </Link>
              </div>
            </div>
            <p className="mt-4 text-[11.5px] leading-relaxed text-slate-500">
              Connect Gemini, OpenAI, Anthropic, or OpenRouter and launch the
              always-on floating voice orb with <code className="font-mono">thezero ui</code>.
            </p>
          </div>

          {/* Card 2: Direct macOS download */}
          <div className="rounded-2xl bg-white/95 backdrop-blur p-5 shadow-[0_20px_50px_-16px_rgba(15,23,42,0.2)] border border-white flex flex-col justify-between">
            <div>
              <p className="text-[12px] font-bold text-[#0B1221]">
                Download macOS App
              </p>
              <div className="mt-3">
                <a
                  href="https://github.com/walidboulanouar/freefall/releases"
                  target="_blank"
                  rel="noreferrer"
                  className="inline-flex items-center gap-2 rounded-full bg-[#0B1221] px-4 py-2 text-[12px] font-semibold text-white hover:bg-[#17233D] transition-colors"
                >
                  <Apple className="h-3.5 w-3.5" />
                  <span>Download TheZero (macOS)</span>
                </a>
              </div>
            </div>
            <p className="mt-4 text-[11.5px] leading-relaxed text-slate-500">
              Universal macOS 14+ build for Apple Silicon. Drag to Applications
              and grant Accessibility access.
            </p>
          </div>

          {/* Card 3: CLI Quickstart */}
          <div className="sm:col-span-2 rounded-2xl bg-white/95 backdrop-blur p-5 shadow-[0_20px_50px_-16px_rgba(15,23,42,0.2)] border border-white flex flex-col justify-between">
            <div>
              <p className="text-[12px] font-bold text-[#0B1221] mb-2.5">
                Launch TheZero Desktop Overlay locally
              </p>
              <CopyCodeBlock code={`thezero ui`} />
            </div>
            <p className="mt-3.5 text-[11.5px] leading-relaxed text-slate-500">
              Starts the local Control Center and always-on floating orb on Windows.
            </p>
          </div>
        </div>

        <div className="mt-8 flex flex-col items-center gap-3">
          <p className="text-[12.5px] font-medium text-[#0B1221]/80">
            Want release notes, SHA-256 checksums, or preview builds?
          </p>
          <a
            href="https://github.com/walidboulanouar/freefall/releases"
            target="_blank"
            rel="noreferrer"
            className="inline-flex items-center gap-1.5 rounded-full bg-white px-5 py-2 text-[12.5px] font-semibold text-[#0B1221] shadow-md hover:bg-slate-50 transition-colors"
          >
            <span>View releases</span>
            <ArrowUpRight className="h-3.5 w-3.5" />
          </a>
        </div>
      </div>
    </section>
  );
}
