import type { Metadata } from "next";
import "./globals.css";

export const metadata: Metadata = {
  title: "TheZero | Speak, it listens.",
  description:
    "Voice and screen agent for Windows and macOS that works with any model. Speak naturally, see live steps, and keep ambient mic audio local.",
};

export default function RootLayout({
  children,
}: Readonly<{
  children: React.ReactNode;
}>) {
  return (
    <html lang="en" className="scroll-smooth antialiased">
      <body className="min-h-screen bg-white text-[#0F172A] font-sans selection:bg-[#FF5A36]/15 selection:text-[#0F172A]">
        {children}
      </body>
    </html>
  );
}
