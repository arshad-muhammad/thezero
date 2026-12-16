import React from "react";
import { Navbar } from "@/components/Navbar";
import { HeroSection } from "@/components/HeroSection";
import { ModelsStrip } from "@/components/ModelsStrip";
import { HowItWorksSection } from "@/components/HowItWorksSection";
import { StatesSection } from "@/components/StatesSection";
import { CapabilitiesSection } from "@/components/CapabilitiesSection";
import { AccessibilitySection } from "@/components/AccessibilitySection";
import { CompareSection } from "@/components/CompareSection";
import { OpenSourceSection } from "@/components/OpenSourceSection";
import { FaqSection } from "@/components/FaqSection";
import { BottomCtaSection } from "@/components/BottomCtaSection";
import { Footer } from "@/components/Footer";

export default function Home() {
  return (
    <div className="min-h-screen bg-white text-[#0F172A]">
      <Navbar />
      <main>
        <HeroSection />
        <ModelsStrip />
        <HowItWorksSection />
        <StatesSection />
        <CapabilitiesSection />
        <AccessibilitySection />
        <CompareSection />
        <OpenSourceSection />
        <FaqSection />
        <BottomCtaSection />
      </main>
      <Footer />
    </div>
  );
}
