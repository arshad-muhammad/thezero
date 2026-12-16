import { NextResponse } from "next/server";

export async function POST(req: Request) {
  try {
    const { vendor, model, apiKey } = await req.json();
    const cleanVendor = String(vendor || "").toLowerCase();
    const cleanKey = String(apiKey || "").trim();
    const cleanModel = String(model || "").trim();

    if (cleanVendor === "ollama") {
      const r = await fetch("http://127.0.0.1:11434/api/tags", { signal: AbortSignal.timeout(3000) });
      return NextResponse.json({
        ok: r.ok,
        message: r.ok ? "Ollama is reachable locally." : `Ollama returned HTTP ${r.status}.`,
      });
    }

    if (!cleanKey) {
      return NextResponse.json({ ok: false, message: "Paste an API key to test." }, { status: 400 });
    }

    if (cleanVendor === "gemini") {
      const targetModel = cleanModel || "gemini-3.1-flash-lite";
      const r = await fetch(
        `https://generativelanguage.googleapis.com/v1beta/models/${encodeURIComponent(targetModel)}:generateContent`,
        {
          method: "POST",
          headers: { "content-type": "application/json", "x-goog-api-key": cleanKey },
          body: JSON.stringify({
            contents: [{ role: "user", parts: [{ text: "Reply with ok" }] }],
            generationConfig: { maxOutputTokens: 8 },
          }),
          signal: AbortSignal.timeout(12000),
        }
      );
      return NextResponse.json({
        ok: r.ok,
        message: r.ok ? `Connected to Gemini (${targetModel}).` : `Gemini returned HTTP ${r.status}.`,
      });
    }

    if (cleanVendor === "openai" || cleanVendor === "openrouter" || cleanVendor === "deepseek") {
      const urlMap: Record<string, string> = {
        openai: "https://api.openai.com/v1/models",
        openrouter: "https://openrouter.ai/api/v1/models",
        deepseek: "https://api.deepseek.com/models",
      };
      const r = await fetch(urlMap[cleanVendor], {
        headers: { Authorization: `Bearer ${cleanKey}` },
        signal: AbortSignal.timeout(10000),
      });
      return NextResponse.json({
        ok: r.ok,
        message: r.ok ? `Connected to ${cleanVendor}.` : `${cleanVendor} returned HTTP ${r.status}.`,
      });
    }

    if (cleanVendor === "anthropic") {
      const r = await fetch("https://api.anthropic.com/v1/messages", {
        method: "POST",
        headers: {
          "content-type": "application/json",
          "x-api-key": cleanKey,
          "anthropic-version": "2023-06-01",
        },
        body: JSON.stringify({
          model: cleanModel || "claude-haiku-4-5",
          max_tokens: 4,
          messages: [{ role: "user", content: "hi" }],
        }),
        signal: AbortSignal.timeout(10000),
      });
      return NextResponse.json({
        ok: r.ok,
        message: r.ok ? "Connected to Anthropic." : `Anthropic returned HTTP ${r.status}.`,
      });
    }

    return NextResponse.json({ ok: true, message: "Ready to sync to TheZero Desktop." });
  } catch (err) {
    return NextResponse.json(
      { ok: false, message: err instanceof Error ? err.message : "Connection check failed." },
      { status: 500 }
    );
  }
}
