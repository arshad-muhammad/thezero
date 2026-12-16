"use client";

import React, { useState } from "react";
import Image from "next/image";
import { ChevronLeft, ChevronRight } from "lucide-react";

const STORIES = [
  {
    id: 0,
    headline: "Hands-free control without slowing down.",
    quote:
      "When typing or trackpad use causes fatigue, TheZero turns natural speech into accurate clicks across any Windows or macOS window—without rebuilding your whole workflow.",
    name: "Samira & Lucas",
    role: "Motor accessibility & everyday productivity",
    image: "/images/accessibility-wheelchair.jpg",
    alt: "Person in a wheelchair comfortably using a laptop in bright daylight",
  },
  {
    id: 1,
    headline: "Relief from repetitive strain.",
    quote:
      "Instead of hundreds of tiny pointer movements and shortcut chords every hour, speak the intent once and step in only when you want to.",
    name: "Hannah K.",
    role: "Product Researcher · Ergonomic workflow",
    image: "/images/accessibility-desk.jpg",
    alt: "Woman with glasses working hands-free at a sunny oak desk with a laptop",
  },
  {
    id: 2,
    headline: "Built for multi-tasking studios.",
    quote:
      "Keep your hands on notes, hardware, or sketching while navigating files, terminals, and docs across your screen purely by voice.",
    name: "Claire M.",
    role: "Software Engineer · Open-source contributor",
    image: "/images/accessibility-studio.jpg",
    alt: "Developer standing beside a bright studio desk with an open laptop",
  },
];

export function AccessibilitySection() {
  const [index, setIndex] = useState(0);
  const total = STORIES.length;
  const active = STORIES[index];
  const prevStory = STORIES[(index - 1 + total) % total];
  const nextStory = STORIES[(index + 1) % total];

  return (
    <section
      id="accessibility"
      className="relative overflow-hidden py-20 sm:py-24 px-4 sm:px-6"
      style={{
        background:
          "linear-gradient(180deg, #98B5E8 0%, #B7BDE8 42%, #F3C3A8 88%, #FFFFFF 100%)",
      }}
    >
      <div className="mx-auto max-w-[1180px]">
        <div className="mx-auto max-w-2xl text-center">
          <p className="text-[11px] font-semibold uppercase tracking-[0.14em] text-[#0B1221]/60">
            Accessibility first
          </p>
          <h2 className="mt-2.5 text-[32px] sm:text-[44px] font-extrabold tracking-[-0.03em] leading-[1.08] text-[#0B1221]">
            Built so everyone
            <br />
            can use a computer.
          </h2>
          <p className="mt-3.5 text-[14.5px] sm:text-[15.5px] leading-relaxed text-[#0B1221]/75">
            Voice shouldn&apos;t be a novelty—it should make desktop software
            accessible, comfortable, and fast for every body.
          </p>
        </div>

        {/* Carousel Row with Left & Right Peek Cards */}
        <div className="mt-12 flex items-center justify-center gap-4 lg:gap-6">
          {/* Left peek card */}
          <button
            type="button"
            onClick={() => setIndex((index - 1 + total) % total)}
            aria-label="Previous accessibility story"
            className="hidden lg:block w-28 h-[310px] rounded-2xl bg-white/75 backdrop-blur p-2 shadow-lg overflow-hidden opacity-80 hover:opacity-100 transition-all hover:scale-[1.02] cursor-pointer shrink-0"
          >
            <div className="relative h-full w-full overflow-hidden rounded-xl">
              <Image
                src={prevStory.image}
                alt={prevStory.alt}
                fill
                sizes="120px"
                className="object-cover"
              />
            </div>
          </button>

          {/* Center Main Card */}
          <div className="w-full max-w-[780px] rounded-[28px] bg-white p-5 sm:p-7 shadow-[0_28px_80px_-20px_rgba(15,23,42,0.22)] grid grid-cols-1 md:grid-cols-12 gap-6 items-center">
            <div className="md:col-span-6 flex flex-col justify-between h-full py-2 px-1 sm:px-2">
              <div>
                <h3 className="text-[20px] sm:text-[23px] font-extrabold tracking-tight leading-snug text-[#0B1221]">
                  {active.headline}
                </h3>
                <p className="mt-3.5 text-[13.5px] leading-relaxed text-slate-600">
                  {active.quote}
                </p>
              </div>

              <div className="mt-8 pt-4 border-t border-slate-100 flex items-center justify-between gap-3">
                <div>
                  <p className="text-[13px] font-bold text-[#0B1221]">
                    {active.name}
                  </p>
                  <p className="text-[11.5px] text-slate-500">{active.role}</p>
                </div>

                <div className="flex items-center gap-1.5 lg:hidden">
                  <button
                    type="button"
                    onClick={() => setIndex((index - 1 + total) % total)}
                    aria-label="Previous"
                    className="h-8 w-8 rounded-full border border-slate-200 flex items-center justify-center text-slate-600 hover:bg-slate-50"
                  >
                    <ChevronLeft className="h-4 w-4" />
                  </button>
                  <button
                    type="button"
                    onClick={() => setIndex((index + 1) % total)}
                    aria-label="Next"
                    className="h-8 w-8 rounded-full border border-slate-200 flex items-center justify-center text-slate-600 hover:bg-slate-50"
                  >
                    <ChevronRight className="h-4 w-4" />
                  </button>
                </div>
              </div>
            </div>

            <div className="md:col-span-6">
              <div className="relative aspect-[4/4.2] w-full overflow-hidden rounded-2xl bg-slate-100">
                <Image
                  src={active.image}
                  alt={active.alt}
                  fill
                  sizes="(max-width: 768px) 100vw, 400px"
                  className="object-cover object-top"
                />
              </div>
            </div>
          </div>

          {/* Right peek card */}
          <button
            type="button"
            onClick={() => setIndex((index + 1) % total)}
            aria-label="Next accessibility story"
            className="hidden lg:block w-28 h-[310px] rounded-2xl bg-white/75 backdrop-blur p-2 shadow-lg overflow-hidden opacity-80 hover:opacity-100 transition-all hover:scale-[1.02] cursor-pointer shrink-0"
          >
            <div className="relative h-full w-full overflow-hidden rounded-xl">
              <Image
                src={nextStory.image}
                alt={nextStory.alt}
                fill
                sizes="120px"
                className="object-cover"
              />
            </div>
          </button>
        </div>

        {/* Pagination Dots */}
        <div className="mt-7 flex items-center justify-center gap-2">
          {STORIES.map((story, idx) => (
            <button
              key={story.id}
              type="button"
              onClick={() => setIndex(idx)}
              aria-label={`View story ${idx + 1}`}
              className={`h-2 rounded-full transition-all cursor-pointer ${
                idx === index
                  ? "w-6 bg-[#FF5A36]"
                  : "w-2 bg-white/70 hover:bg-white"
              }`}
            />
          ))}
        </div>
      </div>
    </section>
  );
}
