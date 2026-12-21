# TheZero — Phase 10: Advanced Computer Vision & Visual Intelligence

`src/thezero/capture/visual.py` extends Phase 1 (`capture/scene.py`, `capture/ocr.py`, `act/windows_uia.py`) into a unified visual, spatial, and change-detection layer — without replacing any existing capture or OCR subsystem.

## 1. Architecture

- **Fusion (`build_visual_scene`)**: merges UIA semantic elements and WinRT OCR boxes into `VisualScene` / `VisualElement`, dropping OCR duplicates that overlap UIA boxes (`IoU >= 0.35`) so semantic UIA always takes priority.
- **Layout Grouping**: classifies elements into `dialog`, `toolbar`, `sidebar`, `bottom_bar`, and `content`.
- **Spatial & Relational Reasoning (`resolve_spatial_reference`)**: resolves `below`, `above`, `left of`, `right of`, `beside`/`next to`/`near`, `inside`, region queries (`top-right corner`, `error at the bottom`, `on the left`), and ordinals (`first`–`fifth`, `last`). Returns `ambiguous=True` when candidates are equidistant.
- **Visual State & Change Detection (`diff_visual_scenes`)**: detects added/removed elements, enabled/selected/toggle/expand/value transitions, dialog open/close, loading completion, newly appeared errors, and downscaled pixel-diff ROI/fraction.
- **Table & Error Analysis**: `detect_table_rows()` reconstructs exact aligned rows/columns without fabricating values; `diagnose_visible_errors()` flags observed errors and overlapping sibling controls (`IoU >= 0.35`).
- **Stale Grounding Guard (`validate_visual_target`)**: rejects acting when `hwnd` changed, observation age exceeded `max_age_s`, or `frame_seq` drifted.
- **VLM Prep & Deduplication (`prepare_image_for_vlm`)**: optional ROI crop, aspect-preserving downscale, JPEG encode, and SHA-256 prefix hash to avoid sending duplicate/oversized frames to cloud models.
- **Prompt-Injection Safety**: all extracted text in table/error output passes through `memory_store.scan_untrusted_text()`.
- **Phase 9 Event Bridge (`emit_diff_events`)**: forwards meaningful `error_appeared`, `dialog_appeared`, and `loading_finished` transitions directly into `ProactiveAgent`.
- **Phase 2 Grounding Bridge (`ground_visual_action`)**: resolves natural spatial references into validated `ActionTarget`s (preferring UIA semantic identity over OCR coordinates, and refusing stale windows/frames).
- **Multimodal Reasoner (`VisualReasoner` + `list_vision_providers`)**: privacy-gated (`allow_cloud=False` by default), frame-hash cached, and falls back cleanly to local UIA/OCR/layout analysis.

## 2. Known Limitations
- **Chart/diagram numerical estimation**: structural layout/label/table extraction works locally offline; interpreting complex plots, scatter charts, and flowcharts requires an optional multimodal VLM provider (`GEMINI_API_KEY` / `OPENAI_API_KEY`).
- **Interactive multi-monitor / High-DPI desktop captures**: automated checks verify fusion, spatial reasoning, diffs, and ROI math deterministically; live multi-monitor visual benchmarks require an interactive user desktop session.
