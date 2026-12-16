import type { Metadata } from "next";
import "./globals.css";

export const metadata: Metadata = {
  title: "TheZero — Talk, it clicks.",
  description:
    "Open-source voice and screen agent for Windows and macOS. Speak naturally, watch TheZero plan every click, and control your computer with any model.",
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
