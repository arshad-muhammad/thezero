"use client";

import React, { useState } from "react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { ArrowRight, Lock, Mail, User } from "lucide-react";
import { FreefallDroplet, FreefallLogo } from "@/components/FreefallMark";

export default function AuthPage() {
  const router = useRouter();
  const [mode, setMode] = useState<"signup" | "login">("signup");
  const [name, setName] = useState("");
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [error, setError] = useState("");
  const [loading, setLoading] = useState(false);

  async function submit(e: React.FormEvent) {
    e.preventDefault();
    setError("");
    setLoading(true);
    try {
      const endpoint = mode === "signup" ? "/api/auth/signup" : "/api/auth/login";
      const res = await fetch(endpoint, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ name, email, password }),
      });
      const data = await res.json();
      if (!res.ok) {
        setError(data.error || "Authentication failed.");
        return;
      }
      router.push("/dashboard");
      router.refresh();
    } catch {
      setError("Network error. Please try again.");
    } finally {
      setLoading(false);
    }
  }

  return (
    <div className="min-h-screen bg-white text-[#0F172A] flex flex-col">
      <header className="w-full border-b border-slate-200/70 bg-white/90 backdrop-blur-md">
        <div className="mx-auto flex h-14 max-w-[1220px] items-center justify-between px-4 sm:px-6">
          <Link href="/" className="flex items-center">
            <FreefallLogo size={22} />
          </Link>
          <Link
            href="/"
            className="text-[12.5px] font-medium text-slate-600 hover:text-slate-950 transition-colors"
          >
            Back to home
          </Link>
        </div>
      </header>

      <main className="flex-1 px-3 sm:px-6 py-8">
        <div className="relative mx-auto max-w-[1040px] rounded-[28px] overflow-hidden border border-slate-200/70 shadow-[0_24px_80px_-24px_rgba(15,23,42,0.18)] py-14 px-4 sm:px-8">
          <div
            aria-hidden="true"
            className="absolute inset-0 bg-cover bg-bottom"
            style={{ backgroundImage: "url('/images/sunset-clouds.jpg')" }}
          />
          <div
            aria-hidden="true"
            className="absolute inset-0 bg-gradient-to-b from-[#9EB8E8]/90 via-[#B7C7EC]/68 to-[#F7C6A8]/35"
          />

          <div className="relative z-10 mx-auto max-w-[420px] rounded-[24px] bg-white/96 backdrop-blur-xl p-7 shadow-xl border border-white">
            <div className="flex items-center gap-2.5">
              <FreefallDroplet size={28} />
              <div>
                <h1 className="text-[20px] font-extrabold tracking-tight text-[#0B1221]">
                  {mode === "signup" ? "Create your TheZero account" : "Welcome back"}
                </h1>
                <p className="text-[12.5px] text-slate-500">
                  Connect any AI provider and launch the desktop overlay.
                </p>
              </div>
            </div>

            <div className="mt-5 grid grid-cols-2 rounded-xl bg-slate-100 p-1 text-[12px] font-semibold">
              <button
                type="button"
                onClick={() => {
                  setMode("signup");
                  setError("");
                }}
                className={`rounded-lg py-1.5 transition-all cursor-pointer ${
                  mode === "signup" ? "bg-white text-[#0B1221] shadow-xs" : "text-slate-500"
                }`}
              >
                Create account
              </button>
              <button
                type="button"
                onClick={() => {
                  setMode("login");
                  setError("");
                }}
                className={`rounded-lg py-1.5 transition-all cursor-pointer ${
                  mode === "login" ? "bg-white text-[#0B1221] shadow-xs" : "text-slate-500"
                }`}
              >
                Sign in
              </button>
            </div>

            <form onSubmit={submit} className="mt-5 space-y-3.5">
              {mode === "signup" && (
                <div>
                  <label className="block text-[12px] font-semibold text-slate-700 mb-1">
                    Name
                  </label>
                  <div className="relative">
                    <User className="h-4 w-4 text-slate-400 absolute left-3 top-2.5" />
                    <input
                      type="text"
                      value={name}
                      onChange={(e) => setName(e.target.value)}
                      placeholder="Alex Rivera"
                      className="w-full rounded-xl border border-slate-200 bg-white pl-9 pr-3 py-2 text-[13px] focus:outline-none focus:ring-2 focus:ring-[#FF5A36]/30 focus:border-[#FF5A36]"
                    />
                  </div>
                </div>
              )}

              <div>
                <label className="block text-[12px] font-semibold text-slate-700 mb-1">
                  Email
                </label>
                <div className="relative">
                  <Mail className="h-4 w-4 text-slate-400 absolute left-3 top-2.5" />
                  <input
                    type="email"
                    required
                    value={email}
                    onChange={(e) => setEmail(e.target.value)}
                    placeholder="you@example.com"
                    className="w-full rounded-xl border border-slate-200 bg-white pl-9 pr-3 py-2 text-[13px] focus:outline-none focus:ring-2 focus:ring-[#FF5A36]/30 focus:border-[#FF5A36]"
                  />
                </div>
              </div>

              <div>
                <label className="block text-[12px] font-semibold text-slate-700 mb-1">
                  Password
                </label>
                <div className="relative">
                  <Lock className="h-4 w-4 text-slate-400 absolute left-3 top-2.5" />
                  <input
                    type="password"
                    required
                    minLength={6}
                    value={password}
                    onChange={(e) => setPassword(e.target.value)}
                    placeholder="At least 6 characters"
                    className="w-full rounded-xl border border-slate-200 bg-white pl-9 pr-3 py-2 text-[13px] focus:outline-none focus:ring-2 focus:ring-[#FF5A36]/30 focus:border-[#FF5A36]"
                  />
                </div>
              </div>

              {error && (
                <p className="rounded-xl bg-rose-50 border border-rose-200 px-3 py-2 text-[12px] font-medium text-rose-700">
                  {error}
                </p>
              )}

              <button
                type="submit"
                disabled={loading}
                className="w-full inline-flex items-center justify-center gap-2 rounded-full bg-[#0B1221] px-5 py-2.5 text-[13px] font-semibold text-white shadow-md hover:bg-[#17233D] transition-colors disabled:opacity-60 cursor-pointer"
              >
                <span>
                  {loading
                    ? "Working..."
                    : mode === "signup"
                    ? "Create account & continue"
                    : "Sign in to TheZero"}
                </span>
                <ArrowRight className="h-4 w-4" />
              </button>
            </form>
          </div>
        </div>
      </main>
    </div>
  );
}
