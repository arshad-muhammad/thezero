import React from "react";
import { Globe, Mail, MessageSquare, Terminal } from "lucide-react";
import { FreefallLogo, GithubIcon } from "./FreefallMark";

const FOOTER_COLUMNS = [
  {
    title: "Product",
    links: [
      { label: "How it works", href: "#how-it-works" },
      { label: "Live states", href: "#states" },
      { label: "Autonomy modes", href: "#capabilities" },
      { label: "Accessibility", href: "#accessibility" },
      { label: "Compare", href: "#compare" },
    ],
  },
  {
    title: "Resources",
    links: [
      { label: "Download", href: "#install" },
      { label: "Quickstart", href: "#install" },
      { label: "Model setup", href: "#open-source" },
      { label: "FAQ", href: "#faq" },
    ],
  },
  {
    title: "Community",
    links: [
      { label: "GitHub", href: "https://github.com/walidboulanouar/freefall" },
      { label: "Issues", href: "https://github.com/walidboulanouar/freefall/issues" },
      { label: "Contributing", href: "#open-source" },
      { label: "Releases", href: "https://github.com/walidboulanouar/freefall/releases" },
    ],
  },
  {
    title: "Project",
    links: [
      { label: "MIT License", href: "#open-source" },
      { label: "Security & Safety", href: "#states" },
      { label: "Privacy", href: "#faq" },
    ],
  },
];

export function Footer() {
  return (
    <footer className="px-3 sm:px-6 pt-6 pb-4 sm:pb-6 bg-white">
      <div className="mx-auto max-w-[1220px] rounded-[28px] bg-[#0B1221] text-white px-6 sm:px-12 py-12 sm:py-14 shadow-xl">
        {/* Top Row */}
        <div className="grid grid-cols-1 lg:grid-cols-12 gap-10">
          <div className="lg:col-span-5 flex flex-col justify-between">
            <div>
              <h2 className="text-[28px] sm:text-[34px] font-extrabold tracking-[-0.03em] leading-[1.12] text-white">
                Talk, it clicks.
                <br />
                Free and open source.
              </h2>
            </div>

            <div className="mt-8">
              <FreefallLogo dark size={26} />
            </div>
          </div>

          <div className="lg:col-span-7 grid grid-cols-2 sm:grid-cols-4 gap-8">
            {FOOTER_COLUMNS.map((col) => (
              <div key={col.title}>
                <p className="text-[11.5px] font-bold uppercase tracking-wider text-slate-400">
                  {col.title}
                </p>
                <ul className="mt-3.5 space-y-2.5 text-[12.5px] text-slate-300">
                  {col.links.map((link) => (
                    <li key={link.label}>
                      <a
                        href={link.href}
                        className="hover:text-white transition-colors"
                      >
                        {link.label}
                      </a>
                    </li>
                  ))}
                </ul>
              </div>
            ))}
          </div>
        </div>

        {/* Middle Divider & Icon Badges */}
        <div className="mt-12 pt-8 border-t border-white/10 flex flex-col sm:flex-row items-start sm:items-center justify-between gap-6">
          <div>
            <p className="text-[11px] font-semibold uppercase tracking-wider text-slate-400 mb-2.5">
              Connect
            </p>
            <div className="flex items-center gap-2">
              <a
                href="https://github.com/walidboulanouar/freefall"
                aria-label="GitHub"
                className="flex h-8 w-8 items-center justify-center rounded-lg bg-white/8 text-slate-300 hover:bg-white/15 hover:text-white transition-colors"
              >
                <GithubIcon className="h-4 w-4" />
              </a>
              <a
                href="#faq"
                aria-label="Discussions"
                className="flex h-8 w-8 items-center justify-center rounded-lg bg-white/8 text-slate-300 hover:bg-white/15 hover:text-white transition-colors"
              >
                <MessageSquare className="h-4 w-4" />
              </a>
              <a
                href="#install"
                aria-label="Contact"
                className="flex h-8 w-8 items-center justify-center rounded-lg bg-white/8 text-slate-300 hover:bg-white/15 hover:text-white transition-colors"
              >
                <Mail className="h-4 w-4" />
              </a>
            </div>
          </div>

          <div>
            <p className="text-[11px] font-semibold uppercase tracking-wider text-slate-400 mb-2.5 sm:text-right">
              Built for
            </p>
            <div className="flex items-center gap-2">
              {[Terminal, Globe, GithubIcon].map((Icon, i) => (
                <span
                  key={i}
                  className="flex h-8 w-8 items-center justify-center rounded-lg bg-white/8 text-slate-300"
                >
                  <Icon className="h-4 w-4" />
                </span>
              ))}
            </div>
          </div>
        </div>

        {/* Bottom Copyright Bar */}
        <div className="mt-8 pt-5 border-t border-white/10 flex flex-col sm:flex-row items-start sm:items-center justify-between gap-3 text-[11.5px] text-slate-400">
          <p>© 2026 TheZero. Released under the MIT License.</p>
          <p>Talk, it clicks. Built for open desktop accessibility.</p>
        </div>
      </div>
    </footer>
  );
}
