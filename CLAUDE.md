# CLAUDE.md

Behavioral guidelines to reduce common LLM coding mistakes. Merge with project-specific instructions as needed.

**Tradeoff:** These guidelines bias toward caution over speed. For trivial tasks, use judgment.

## Agent Concurrency Limit (Hard)
**Maximum 1 subagent at any time.** The main agent + 1 subagent = max 2 concurrent processes. Never spawn multiple parallel agents — even if the plan or skill instructions suggest it, serialize them: dispatch one, wait for completion (DONE/DONE_WITH_CONCERNS/BLOCKED), then dispatch the next.

## 0. Code Work Goes Through codebase-memory-mcp (Hard Boundary)

**Reading, planning, or editing code — ground in the code graph first, not memory.**

- **Plan/edit:** `search_graph`, `trace_path`, `get_code_snippet` to find symbols and know every caller before touching them.
- **After editing:** re-trace callers of changed symbols and run tests/build. "Looks right" ≠ verified.
- Not indexed → `index_repository` first; changed outside this session → `detect_changes` / re-index.
- Text, configs, docs: Grep/Glob/Read freely. Always Read before editing.

## 1. Think Before Coding

**Don't assume. Don't hide confusion. Surface tradeoffs.**

Before implementing:
- State your assumptions explicitly. If uncertain, ask.
- If multiple interpretations exist, present them - don't pick silently.
- If a simpler approach exists, say so. Push back when warranted.
- If something is unclear, stop. Name what's confusing. Ask.

## 2. Simplicity First

**Minimum code that solves the problem. Nothing speculative.**

- No features beyond what was asked.
- No abstractions for single-use code.
- No "flexibility" or "configurability" that wasn't requested.
- No error handling for impossible scenarios.
- If you write 200 lines and it could be 50, rewrite it.

Ask yourself: "Would a senior engineer say this is overcomplicated?" If yes, simplify.

## 3. Surgical Changes

**Touch only what you must. Clean up only your own mess.**

When editing existing code:
- Don't "improve" adjacent code, comments, or formatting.
- Don't refactor things that aren't broken.
- Match existing style, even if you'd do it differently.
- If you notice unrelated dead code, mention it - don't delete it.

When your changes create orphans:
- Remove imports/variables/functions that YOUR changes made unused.
- Don't remove pre-existing dead code unless asked.

The test: Every changed line should trace directly to the user's request.

## 4. Goal-Driven Execution

**Define success criteria. Loop until verified.**

Transform tasks into verifiable goals:
- "Add validation" → "Write tests for invalid inputs, then make them pass"
- "Fix the bug" → "Write a test that reproduces it, then make it pass"
- "Refactor X" → "Ensure tests pass before and after"

For multi-step tasks, state a brief plan:
```
1. [Step] → verify: [check]
2. [Step] → verify: [check]
3. [Step] → verify: [check]
```

Strong success criteria let you loop independently. Weak criteria ("make it work") require constant clarification.

---

**These guidelines are working if:** fewer unnecessary changes in diffs, fewer rewrites due to overcomplication, and clarifying questions come before implementation rather than after mistakes.

## Project status

CutFinder is **implemented** (v1.3+). Source code lives in `backend/cutfinder/` and `macos/CutFinder/`. Build/lint/test commands:
- **Setup:** `make setup` (mise + Brewfile deps incl. xcodegen + uv sync)
- **Native app (dev):** `make mac` (XcodeGen + Debug build of `macos/`; runs this repo's `backend/.venv` as a child process)
- **Engine only:** `make backend` (uvicorn --reload on :5081, for API work)
- **Unit tests:** `make test` → pytest (e.g. 630 total, all passed)
- **Integration tests:** `make test-integration` (real OpenAI-compatible server + ffmpeg/mlx-whisper/Silero)
- **Single test:** `pytest tests/unit/test_file.py::test_name -v`

Read `docs/proposal.md` first; it is the source of truth for scope, the model pipeline, and the hard constraints below. The original author communicates in Chinese, and A-roll narration is Chinese — user-facing text and AI prompts default to Chinese.

## What CutFinder does

A local, offline macOS tool (runs as a local web app on `localhost`) that catalogs personal Vlog footage. It auto-classifies each clip as **A-roll** (has spoken narration) or **B-roll** (pure visuals), generates a Chinese summary + tags for A-roll, generates visual tags for B-roll, makes thumbnails, and organizes copies by shooting date and type so footage is searchable later. Inspired by Argus (github.com/discoposse/argus).

## Non-negotiable constraints

These come directly from the user and override convenience:

1. **Original files are read-only.** Every organizing action happens on *copies* in a separate target library. Never move, rename, or modify source files.
2. **Shooting time must never change.** Embedded QuickTime/EXIF capture time is preserved (it is never written), and copies preserve filesystem times (`shutil.copy2`). Classification date is derived from embedded capture time; fall back to file creation time only when absent, and flag that in the UI.
3. **Fully local / offline.** No footage leaves the machine. All inference runs on the user's Apple Silicon Mac.
4. **Idempotent rescans.** Re-scanning only processes new files (dedup by file fingerprint); never re-copy or duplicate.

## Architecture (implemented)

- **Backend:** Python + FastAPI (`backend/cutfinder/`). **DB:** SQLite, stored at `<library>/.cutfinder/catalog.sqlite` (thumbnails under `.cutfinder/thumbnails/`). **UI:** native SwiftUI app in `macos/` (XcodeGen, Swift 6, styled after IndexVoice) talking to the FastAPI engine over `/api/*`; it owns the engine process (parent-PID watchdog). All screens (library/filters/detail/jobs/logs/settings, Cut Assistance, subtitle export) are native The old Vite + React web UI and the WKWebView shell were removed (2026-12-06); `make app` packages the native app. **Video:** ffmpeg/ffprobe for metadata, thumbnails, and frame extraction.

- **Library layout:** copies land at `<library>/YYYY-MM-DD/A-roll/` or `.../B-roll/`. Date-first, then type.

### Model serving — this is the part that requires care

Text and vision are **served by a local OpenAI-compatible server** — any server that exposes the standard `/chat/completions` API works (OMLX at github.com/jundot/omlx is the reference implementation this project was built against; LM Studio, Ollama's OpenAI-compat endpoint, and vLLM are also fine). The endpoint and key are configured via `OPENAI_BASE_URL`/`OPENAI_API_KEY` in Settings (or `~/.cutfinder/config.json`). Models are *not* run as separate mlx-vlm processes — you call the same `/chat/completions` endpoint, by default with the one multimodal model name for both roles.

- **A-roll text summary + tags:** the multimodal model in its text role — `Qwen4-35B-A3B` by default.
- **B-roll visual tags + description:** the same model in its vision role — send extracted frames as base64 images using the standard OpenAI vision message format.
- **One model, two settings fields:** `text_model` and `vision_model` stay separate (keep them separate; don't merge) but both default to `Qwen4-35B-A3B` — one multimodal model now serves all text AND vision work. Qwen3-VL (any size) and Qwen3.6-35B-A3B are no longer used.
- The server should handle load/unload and memory (LRU eviction, model pinning, per-model TTL) — OMLX does this.

**Speech is the exception (the server does not serve audio):** A-roll transcription runs as a **separate local process**, selectable via the machine-global `transcription_engine` pref (Settings → Speech engine). One choice governs *all* A-roll speech work — catalog transcription, keyframe reasoning over the stored transcript, and subtitle export:
- **`whisper`** — `mlx-whisper` large-v3 (default `mlx-community/whisper-large-v3-mlx`). See `adapters/mlx_whisper.py`.
- **`qwen`** — local **Qwen3-ASR + Qwen3-ForcedAligner** via `mlx-audio` (`adapters/qwen_transcriber.py`): VAD-chunk the audio → Qwen3-ASR per chunk for accurate Chinese/zh-en text → ForcedAligner for real per-character timestamps → group into cues. More accurate on Chinese and gives non-drifting subtitle timing. The aligner caps at ~400s/call, so chunks are bounded (`qwen_max_chunk_s`, default 60, max 300). **The OpenAI-compatible server can't serve the ForcedAligner over HTTP** (its `/audio/transcriptions` has no text param), so it must run locally. Models download into `models/qwen/`.

A/B classification uses a lightweight **Silero VAD** speech-presence check, also separate.

### Per-clip pipeline

Scan source folder(s) → dedup by fingerprint → ffprobe metadata + ffmpeg thumbnail → Silero VAD speech check:
- **Speech present → A-roll:** the configured speech engine produces the full transcript (stored) → Qwen4 (via the OpenAI-compatible server) summary + tags.
- **No speech → B-roll:** ffmpeg keyframes → Qwen4 (via the OpenAI-compatible server, base64) visual tags + description.

Then write metadata/type/summary/tags/transcript/thumbnail path to SQLite and copy the original into the dated library folder. A/B verdicts and tags are AI-generated but **user-correctable**, and corrections are remembered.

## Scope boundaries

In v1: requirements 0–7 (custom folders, time preservation, A/B detection, A-roll summary, date+type organization, tags, thumbnails, OpenAI-compatible server integration). **Implemented:** keyframe suggestions (req 8), native macOS `.app` packaging, subtitle export (iTT/SRT + FCPXML caption track), rough-cut director agent with per-day mini-agents and critic review, vocal separation (Demucs) before transcription. Variety-show effects added to the rough cut automatically (library in `~/Library/Application Support/CutFinder/effects/`, renders in `<library>/<date>/effects/`). The rough cut's notes list the A-roll it left out with a reason per clip (written after the cut, stored per day); a clip can be added back to the rough cut, sent as a new project or inserted into the current Final Cut Pro project. Cut Assistance (needs Final Cut Pro 13): sends the rough cut into a Final Cut Pro library and adds, swaps or removes effects and the user's own sounds (library in `~/Library/Application Support/CutFinder/sounds/`) and deletes, shortens, splits or moves footage from the chat (cuts are listed and confirmed first; no effect is added by itself after a cut), always as a new project (`原名 · 助手 v2`); reads pictures of effects; remembers habits in `~/Library/Application Support/CutFinder/assistant-memory.json`. **Deferred:** cutting by content (slips, pauses), swapping footage or editing subtitles from the chat, FCPXML Keywords/clip-level keyword mapping.
