import React from "react";

const PROVIDERS = [
  {
    name: "OpenAI",
    icon: (
      <svg viewBox="0 0 24 24" className="h-4 w-4" fill="none" stroke="currentColor" strokeWidth="1.8">
        <circle cx="12" cy="12" r="8" />
        <path d="M12 4v16M5 8l14 8M19 8L5 16" />
      </svg>
    ),
  },
  {
    name: "Anthropic",
    icon: (
      <svg viewBox="0 0 24 24" className="h-4 w-4" fill="none" stroke="currentColor" strokeWidth="2">
        <path d="M15 5l4 14M9 5L5 19M7 14h6" />
      </svg>
    ),
  },
  {
    name: "Gemini",
    icon: (
      <svg viewBox="0 0 24 24" className="h-4 w-4" fill="currentColor">
        <path d="M12 2c.6 5.2 4.8 9.4 10 10-5.2.6-9.4 4.8-10 10-.6-5.2-4.8-9.4-10-10 5.2-.6 9.4-4.8 10-10Z" />
      </svg>
    ),
  },
  {
    name: "OpenRouter",
    icon: (
      <svg viewBox="0 0 24 24" className="h-4 w-4" fill="none" stroke="currentColor" strokeWidth="1.9">
        <path d="M4 12h7l4-5h5M11 12l4 5h5" />
        <circle cx="4" cy="12" r="1.5" fill="currentColor" />
      </svg>
    ),
  },
  {
    name: "Ollama",
    icon: (
      <svg viewBox="0 0 24 24" className="h-4 w-4" fill="none" stroke="currentColor" strokeWidth="1.8">
        <rect x="6" y="7" width="12" height="12" rx="5" />
        <path d="M9 7V4.5M15 7V4.5M9.5 12h.01M14.5 12h.01" />
      </svg>
    ),
  },
  {
    name: "LM Studio",
    icon: (
      <svg viewBox="0 0 24 24" className="h-4 w-4" fill="none" stroke="currentColor" strokeWidth="1.8">
        <rect x="4" y="4" width="16" height="16" rx="4" />
        <path d="M9 9v6h6" />
      </svg>
    ),
  },
  {
    name: "vLLM",
    icon: (
      <svg viewBox="0 0 24 24" className="h-4 w-4" fill="none" stroke="currentColor" strokeWidth="2">
        <path d="M5 7l7 11L19 7" />
      </svg>
    ),
  },
];

export function ModelsStrip() {
  return (
    <section className="py-8 px-4 border-b border-slate-100">
      <div className="mx-auto max-w-[1060px] text-center">
        <p className="text-[10.5px] font-semibold uppercase tracking-[0.14em] text-slate-400">
          Works with the models you already trust
        </p>
        <div className="mt-5 flex flex-wrap items-center justify-center gap-x-8 gap-y-4 sm:gap-x-11">
          {PROVIDERS.map((provider) => (
            <div
              key={provider.name}
              className="inline-flex items-center gap-2 text-slate-600 hover:text-slate-950 transition-colors"
            >
              <span className="text-slate-500">{provider.icon}</span>
              <span className="text-[13.5px] font-semibold tracking-tight">
                {provider.name}
              </span>
            </div>
          ))}
        </div>
      </div>
    </section>
  );
}
