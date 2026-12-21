# Building & Training Your Own Zero-API-Key `thezero-brain`

This guide explains **Tier 3 Phase 4**: running a 100% local, zero-API-key Vision-Language Brain via **Ollama**—and optionally LoRA fine-tuning a small model directly on your own TheZero DSL traces.

## 1. Run `ollama:thezero-brain` in 2 Minutes (No Training Needed)

1. Install [Ollama](https://ollama.com/download) for Windows.
2. Pull a compact local vision model and create TheZero's custom profile:

```powershell
ollama pull qwen2.5vl:3b
ollama create thezero-brain -f scripts/Modelfile.thezero
```

*(On GPUs with ≥8 GB VRAM, you can swap `FROM qwen2.5vl:3b` for `FROM qwen3-vl:8b` in `scripts/Modelfile.thezero`.)*

3. Open **TheZero Control Center** (`http://127.0.0.1:8768`):
   - **Vendor:** `Ollama (Local)`
   - **Model ID:** `thezero-brain`
   - **Speech-to-Text (STT):** `Parakeet v3 (Offline on this PC)`
   - **Safety Checker:** `Local fast checker (offline)`

You now have a **100% offline, $0, zero-API-key** voice + screen agent.

## 2. Export Your Own Verified Dataset

After running TheZero locally, traces live under `%USERPROFILE%\.thezero\runs\*.jsonl`. Export them (with automatic secret/token redaction) to ChatML or Alpaca JSONL:

```powershell
# ChatML (Unsloth / TRL) with starter DSL seed examples included
.\.venv\Scripts\python.exe scripts/export_dataset.py --include-seed --redact-emails --out datasets/thezero-train.jsonl

# Alpaca format (LLaMA-Factory)
.\.venv\Scripts\python.exe scripts/export_dataset.py --format alpaca --include-seed --out datasets/thezero-alpaca.jsonl
```

## 3. Fine-Tune with LoRA (Colab / Kaggle / Local GPU)

Using **Unsloth** or **HuggingFace TRL** on `Qwen2.5-VL-3B-Instruct` (or `Qwen3-VL-4B-Instruct`):
- Load `datasets/thezero-train.jsonl` (`messages` column).
- Train a lightweight LoRA adapter (`r=16`, `lora_alpha=32`, `lr=2e-4`, `3 epochs`).
- Merge & export quantized **GGUF (`q4_k_m`)** as `thezero-brain.gguf`.

## 4. Load Your Fine-Tuned Brain into TheZero

Update line 10 of `scripts/Modelfile.thezero`:

```dockerfile
FROM ./thezero-brain.gguf
```

Then rebuild and use it locally:

```powershell
ollama create thezero-brain -f scripts/Modelfile.thezero
```

No API key, no cloud upload—**your own specialized TheZero brain**.
