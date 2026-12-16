import React from "react";
import Link from "next/link";
import { Download, User } from "lucide-react";
import { FreefallLogo, GithubIcon } from "./FreefallMark";

const NAV_LINKS = [
  { label: "How it works", href: "#how-it-works" },
  { label: "States", href: "#states" },
  { label: "Modes", href: "#capabilities" },
  { label: "Accessibility", href: "#accessibility" },
  { label: "Compare", href: "#compare" },
  { label: "FAQ", href: "#faq" },
];

export function Navbar() {
  return (
    <header className="sticky top-0 z-50 w-full bg-white/88 backdrop-blur-md border-b border-slate-200/70">
      <div className="mx-auto flex h-14 max-w-[1220px] items-center justify-between px-4 sm:px-6">
        <a href="#" className="flex items-center focus:outline-none">
          <FreefallLogo size={22} />
        </a>

        <nav
          aria-label="Primary navigation"
          className="hidden md:flex items-center gap-6"
        >
          {NAV_LINKS.map((link) => (
            <a
              key={link.href}
              href={link.href}
              className="text-[12.5px] font-medium text-slate-600 hover:text-slate-950 transition-colors"
            >
              {link.label}
            </a>
          ))}
        </nav>

        <div className="flex items-center gap-2.5">
          <a
            href="#open-source"
            aria-label="TheZero on GitHub"
            className="inline-flex h-8 w-8 items-center justify-center rounded-full text-slate-600 hover:bg-slate-100 hover:text-slate-900 transition-colors"
          >
            <GithubIcon className="h-4 w-4" />
          </a>
          <Link
            href="/auth"
            className="inline-flex items-center gap-1.5 rounded-full border border-slate-200 bg-white px-3 py-1.5 text-[12px] font-semibold text-slate-700 hover:bg-slate-50 transition-colors"
          >
            <User className="h-3.5 w-3.5" />
            <span>Sign in</span>
          </Link>
          <Link
            href="/dashboard"
            className="inline-flex items-center gap-1.5 rounded-full bg-[#0B1221] px-3.5 py-1.5 text-[12px] font-semibold text-white shadow-sm hover:bg-[#162038] transition-colors"
          >
            <Download className="h-3.5 w-3.5" />
            <span>Get App</span>
          </Link>
        </div>
      </div>
    </header>
  );
}
