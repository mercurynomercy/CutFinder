# CutFinder

<p align="center">
  <img src="branding/full-logo.png" alt="CutFinder logo" width="200"/>
</p>

## Example

<p align="center">
  <img src="docs/images/example.png" alt="CutFinder UI — thumbnail wall with date grouping, filters and detail panel"/>
</p>

<p align="center">
  <img src="docs/images/ai_rough_cut.png" alt="CutFinder rough-cut director (beta) — chat on the left, a date-chaptered shot list with timecodes and thumbnails on the right"/>
  <br/>
  <em>Rough-cut director (beta) — chat your requirements, get a date-chaptered shot list.</em>
</p>

> A local, offline tool that automatically classifies, tags, summarizes, and organizes your Vlog footage. Inspired by [Argus](https://github.com/discoposse/argus).

**中文文档 → [README-zh.md](./README-zh.md)**

CutFinder takes a pile of **A-roll** (clips with spoken narration — Chinese by default) and **B-roll** (pure visuals, no narration) and automatically **classifies, tags, summarizes, and thumbnails** every clip, so you can later find any shot by date, type, tag, or spoken line. Built for macOS (Apple Silicon) + Final Cut Pro workflows — **fully offline, all AI runs on your own machine.**

> ### ⚠️ Requires an Apple Silicon Mac (M1 or newer)
> CutFinder runs **only on M-series Macs**. Every model runs locally — the text/vision models via a local **OpenAI-compatible inference server** (OMLX is the reference implementation this project was built against, MLX-based; LM Studio, Ollama's OpenAI-compat endpoint, and vLLM also work) and `mlx-whisper` / Qwen3-ASR + ForcedAligner (speech, via Apple's MLX framework) are all **Apple-Silicon-only**. Intel Macs, Windows, and Linux are **not supported**.

---

## Get started — `make app`

CutFinder is a native **SwiftUI** Mac app (`CutFinder.app`, source in [`macos/`](./macos)). It runs the Python analysis engine in the background as a child process, and **installs everything it needs on first launch**. One command builds it.

> **One prerequisite lives outside the app:** a local **OpenAI-compatible model server** — [OMLX](https://github.com/jundot/omlx) is the reference implementation this project was built against (LM Studio, Ollama's OpenAI-compat endpoint, and vLLM also work). Install one and load `Qwen3.6-35B-A3B` (text) + `Qwen3-VL-8B` (vision). CutFinder detects it on first run and **guides you if it's missing** — scanning / transcription / thumbnails still work without it; only A-roll summaries and B-roll tags need it.

### 1. Build the app

```bash
git clone <repo> && cd CutFinder
make app          # → dist/CutFinder.app (and dist/CutFinder.dmg)
```

`make app` generates the Xcode project with **XcodeGen** and builds it in Release, then bundles the Python engine source into the app. The build host needs **Xcode** (Swift 6) and `xcodegen` (`brew install xcodegen`, also installed by `make setup`). Anyone running a *prebuilt* `.app` needs neither.

### 2. Install & first launch

Drag `dist/CutFinder.app` to `/Applications` and double-click:

- **First launch self-installs everything.** A native setup screen shows progress while it syncs its runtime, installs `uv` and `ffmpeg` (auto `brew install` when Homebrew is present, otherwise it guides you), creates the Python environment (`uv sync`), and downloads the Whisper + Demucs models (~3 GB). Later launches start in a second.
- **The engine starts automatically** with the app. Its status light sits at the bottom of the left icon rail (hover for state and port); the **服务 (Service)** menu can restart it, open its log file, or reveal the library in Finder.
- **Standard Mac app behavior** — native menus and shortcuts; closing the last window or ⌘Q quits the app and stops the engine cleanly (a parent-PID watchdog makes sure it never outlives the app).
- The runtime lives in `~/Library/Application Support/CutFinder/` (**outside the .app bundle**, for clean updates/signing); logs are at `launch.log` there.

> **Unsigned dev build?** When a Developer ID identity is present `make app` signs with **Hardened Runtime** (and notarizes + staples when `CUTFINDER_NOTARY_PROFILE` is set); otherwise it produces an unsigned dev build whose first open needs **right-click → Open**. Because the Python env and models live outside the bundle, only the Swift binary is signed (without a Developer ID it is ad-hoc signed for local use).

### 3. Use it

> The interface is currently **Chinese only** (the old web UI's EN/ZH switch has not been ported yet). AI output language is still selectable.

1. **Configure the AI service** — **Settings (⌘,) → AI 模型服务** → fill in Base URL / API key / model names → **测试连接** → Save. Stored in `~/.cutfinder/config.json` (machine-wide; the speech engine, Whisper model and the vocal-separation / auto-keyframe toggles are stored there too).
2. **Bind a library** — on first launch the app asks you to choose a library folder (later: **素材库 → 切换** at the bottom of the filter sidebar, or **Settings → 素材**). This is where the organized copies, thumbnails, and the SQLite catalog live (all under `<library>/.cutfinder/`). Takes effect immediately.
3. **Add source folders & scan** — add your footage folder(s) in **Settings → 素材**, then hit **扫描** (⌘R). Each new clip is classified A-roll/B-roll, transcribed/tagged, thumbnailed, and copied into `<library>/YYYY-MM-DD/A-roll(or B-roll)/`. **Photos (`.jpg/.jpeg/.png/.heic`) are cataloged too** — as a separate **Photo** type, copied into `<library>/YYYY-MM-DD/photos/`. Re-scans only process new files (dedup by fingerprint) — originals are never touched.
4. **Browse, search, correct** — the thumbnail wall groups clips by capture date; search (⌘F) and filter by type, date, or tag. Select a clip to open its inspector: fix a wrong A/B verdict or tags (corrections are remembered), generate keyframe suggestions, read the transcript.
5. **Rough cut & subtitles** — chat with the rough-cut director (⌘3) to get a shot list, or export Final Cut Pro-native **iTT + SRT** subtitles for a finished cut (⌘4).

> Prefer running from source (for development)? See [Run from source](#run-from-source-development) below.

---

## What it does

- **Native Mac app** — SwiftUI, light theme, an icon rail for the five areas (素材库 / 任务队列 / 粗剪导演 / 字幕导出 / 后端日志, ⌘1–⌘5) plus Settings (⌘,). Thumbnails load straight from disk; open / reveal / folder pickers are native.
- **Automatic A-roll / B-roll classification** — detects the presence of spoken narration (Silero VAD). The verdict is correctable by hand, and corrections are remembered.
- **A-roll summary + tags** — the configurable speech engine transcribes the Chinese narration → a Qwen text model summarizes it. The full transcript is stored and searchable.
- **Selectable speech engine (Whisper or Qwen3-ASR + ForcedAligner)** — pick in Settings; the choice drives *all* A-roll speech work (transcription, keyframes, subtitle export). The Qwen pair is recommended for Chinese / zh-en mixed audio: accurate text + real per-character timestamps via local forced alignment (no whisper timing drift), VAD-chunked so it scales to long video. See [Model serving](#model-serving).
- **B-roll visual tags + description** — extracted frames are sent to a vision model that describes what's on screen.
- **Photo cataloging** — still photos (`.jpg/.jpeg/.png/.heic`; HEIC decoded via `pillow-heif`) are scanned alongside video and cataloged as a separate **Photo** type: a JPEG preview is sent to the vision model for a description + tags, EXIF capture time dates them (falling back to file time), and the original is copied to `<library>/YYYY-MM-DD/photos/photo-0001.ext`. Photos have no transcript, keyframes, or re-analysis. The supported photo extensions are editable in Settings.
- **Switchable AI output language** — summaries / visual descriptions can be generated in **Chinese or English** (defaults to Chinese), chosen in Settings.
- **Auto-organize and rename by capture date + type** — copies land in `<library>/YYYY-MM-DD/A-roll(or B-roll)/` (photos in `.../photos/`) and are renamed in order as `A-0001.ext` / `B-0001.ext` / `photo-0001.ext` (counted per date/type folder). Even when AI analysis fails, the original is still filed by date + type (status flagged `partial`); the AI summary/tags are best-effort. The inspector shows both the library copy path and the original source path, each with a reveal-in-Finder button.
- **Thumbnail wall + multi-dimensional search** — clips are **grouped by capture date** (one collapsible block per date with a sticky header). The search box filters live by filename / summary / description / tags; the filter sidebar (⌘\\ to hide) filters by type / month-day / tag, plus newest/oldest sort. The tag filter is sorted by frequency, searchable, and collapses when there are many tags. Clips with incomplete analysis (`partial`) carry a "partial" badge on the thumbnail.
- **Clip inspector** — selecting a thumbnail opens an inspector panel on the right; the AI summary/description is read-only, tags stay editable (add/delete), and corrections are remembered.
- **One-click Open / Reveal in Finder** — double-click a card (or use its hover play button / context menu) to open the video in the default player; date-group headers open that date's folder in Finder.
- **Re-analyze a single clip** — re-run the AI with one click (when changing models or unhappy with the result), preserving your manual corrections and tags. If the A/B verdict was wrong, toggle the type in the inspector — the copy is **moved** to the correct A-roll/B-roll folder and renamed, and `library_path` is updated.
- **Keyframe suggestions (cut points + highlight frames)** — for each clip, up to N ranked editing suggestions (default 3, configurable): **A-roll uses the text model over the transcript**, **B-roll uses Qwen3-VL over sampled frames**. Each suggestion carries in/out timecodes, a representative frame, and a one-line rationale. Suggestions can auto-queue after a scan (a Settings toggle, **off by default** since it's the most expensive step) or be generated on demand in the inspector; gallery cards show a "has suggestions" badge.
- **Subtitle export for finished cuts** — pick any edited video → re-transcribe with the configured speech engine (vocals isolated first to strip BGM) → export Final Cut Pro-native **iTT + SRT** into a folder you choose (source video stays read-only, subtitle language follows the AI output language, transcribe-only — no translation). With the Qwen engine, timestamps come from real forced alignment so cues stay accurate on long clips. The export shows a **live progress bar synced to the real backend progress** (vocal separation → transcription → AI line-breaking), and keeps running if you switch tabs.
- **Rough-cut director — conversational shot list (beta)** — describe the cut you want in chat (date range, target length, aspect ratio, style/rhythm) and a local Qwen text model drafts a precise, in/out-level **shot list** from your cataloged footage: chaptered **by shooting date**, ordered along the real shooting timeline within each day, with an A-roll narration spine (transcript-driven) plus B-roll cutaways. The screen has **three columns**: conversations on the left, the chat thread in the middle, and the live/finished date-chaptered shot list on the right (click a thumbnail to play the clip; right-click to jump to it in the library). Each row shows the clip's date and file so you can find the source fast; copy the whole plan as Markdown into your editor. Scoping (dates / length / aspect) is parsed straight from your message, and generation runs **a scoped tool loop per shooting date** (the model deep-dives transcripts and peeks at B-roll frames only as needed) for reliability on local models, showing **live progress and rendering finished dates while the rest generate** (the finished progress trace collapses to a one-line "generation steps" summary you can expand). **If your request is ambiguous** — no date range across a multi-date library, or no target duration — the director asks a quick clarifying question as clickable chips instead of guessing; picking one resumes generation exactly where that day's tool loop paused. Follow-up edits like "add a day" or "redo 5/3" **merge into** the existing shot list instead of replacing it, and an optional **critic review pass** (off by default) re-checks subjective quality and redoes the dates it flags. The **director prompt** and these generation options live in the **导演设置** sheet. Read-only over the catalog — it never renders or exports an edit project. **Still in beta and actively being improved.**
- **Capture-date display** — both thumbnail cards and the inspector show each clip's capture time (embedded capture time preferred, falling back to file creation time).
- **Task queue management** — a dedicated Task Queue page lists every scan / re-analyze job, with delete, retry-failed, and global pause/resume; scanning prompts you when the queue is paused. A running scan/keyframe job shows a progress strip under the library, and the rail's 任务队列 icon carries an activity dot.
- **Progress re-attaches** — the subtitle export and the rough-cut director re-attach to work still running in the engine after you switch tabs or relaunch the app, so you don't have to re-trigger anything.
- **Settings → Maintenance** — a dedicated section holds housekeeping: **"Clean up deleted files"** removes orphaned catalog entries (plus thumbnails/keyframes) for copies you deleted straight from the library folder (skipped, not wiped, if the library is unreachable — e.g. an external drive unmounted), and a shortcut to the live **后端日志 (Logs)** screen. Originals are never touched.
- **Bind your library at runtime** — pick a folder on first launch or switch later; it takes effect with no restart (a `CUTFINDER_LIBRARY` env var overrides it for one run without persisting).
- **Auto-refresh after scan** — when a job finishes, the app refreshes the thumbnail wall and the open inspector automatically.

### Never touch the originals (core constraints)

- **Originals are read-only** — all organizing happens on copies in a separate library.
- **Capture time never changes** — embedded QuickTime/EXIF capture time is never written. Copies preserve filesystem modified/accessed times, and additionally preserve the **creation (birth) time** on macOS. Renames/relocations are same-volume renames and touch no timestamps.
- **Offline** — footage never leaves your machine.
- **Idempotent** — re-scans only process new files (dedup by fingerprint); nothing is copied twice.

---

## Architecture overview

```
Native app (SwiftUI, macos/) — owns the engine process (parent-PID watchdog)
   │ HTTP (REST) on 127.0.0.1, free port from 5080
API layer (FastAPI, thin)
   │  create_app() wires real adapters into a mutable LibraryContext (library bound at runtime)
Orchestration (Pipeline Orchestrator + background queue/SSE progress)
   │  depends only on interfaces (Protocols)
Adapters ── ffmpeg/ffprobe · Silero VAD · mlx-whisper / Qwen3-ASR+ForcedAligner · OpenAI-compatible server (text + vision) · Pillow (photos) · SQLite
```

Every external dependency hides behind an interface; business logic depends only on those interfaces, so modules are independently swappable and testable. See [`docs/detailed-design.md`](./docs/detailed-design.md).

### Model serving

| Purpose | Model | How it runs |
|---|---|---|
| A-roll summary/tags (text) | `Qwen3.6-35B-A3B` | Local OpenAI-compatible server (`/chat/completions`) |
| B-roll visual recognition (vision) | `Qwen3-VL-8B` | Same server, frames sent as base64 |
| Photo description + tags (vision) | `Qwen3-VL-8B` | Same server, a JPEG preview of the photo sent as base64 |
| A-roll speech transcription | **Speech engine, selectable in Settings:** `mlx-whisper` (default `mlx-community/whisper-large-v3-mlx`) **or** Qwen3-ASR + ForcedAligner (`mlx-community/Qwen3-ASR-1.7B-8bit` + `Qwen3-ForcedAligner-0.6B-8bit`) | Separate local process (the server does not serve audio) |
| A/B speech detection | Silero VAD | Local |
| Vocal separation (strip BGM before transcribing) | Demucs (`htdemucs`, ~80 MB) | Local (torch/MPS); isolates vocals, then transcribes |

Text and vision models are **both served by a local OpenAI-compatible server** — any server that exposes the standard `/chat/completions` API works. [OMLX](https://github.com/jundot/omlx) is the reference implementation this project was built against (Apple-Silicon inference server, menu-bar app); LM Studio, Ollama's OpenAI-compat endpoint, and vLLM are also fine. Models are switched via the `model` name on the same endpoint — the server handles load/unload and memory (LRU eviction, model pinning, per-model TTL) so both models can coexist.

**Speech engine (Settings → Speech engine).** One choice governs *all* A-roll speech work — catalog transcription, keyframe reasoning, and subtitle export:
- **Whisper** — `mlx-whisper` large-v3. Solid for English.
- **Qwen3-ASR + ForcedAligner** (recommended for Chinese / zh-en mixed audio) — Qwen3-ASR transcribes far more accurately than whisper on Chinese, and the ForcedAligner gives real per-character timestamps, so subtitles stay correctly timed to the end of long clips (whisper's timing drifted on long footage). Audio is split at silences (Silero VAD) into chunks (default 60s, max 300s — the aligner can only timestamp ~400s per chunk) so it scales to arbitrarily long video. Both models run locally via `mlx-audio` (the OpenAI-compatible server can't serve the aligner over HTTP — no text param on `/audio/transcriptions`).

Background music mixed into footage gets transcribed as garbage or triggers Whisper hallucinations. Before transcribing, [Demucs](https://github.com/adefossez/demucs) isolates the vocal stem and drops the accompaniment. **Subtitle export (finished cuts) always separates**; the **A-roll ingest pipeline has a `vocal_separation` toggle, off by default** (raw footage usually has no added music). On separation failure it falls back to the raw audio so transcription never breaks.

> ⚠️ The model names must match exactly the ids your server has loaded. The default vision model is `Qwen3-VL-8B`; if your server exposes a suffixed id, change `vision_model` / `text_model` in Settings or in `<library>/.cutfinder/config.json`.

---

## Requirements

### Required

| Dependency | Notes |
|------|------|
| **macOS + Apple Silicon** | AI inference needs the Metal GPU — cannot run in Docker / x86 macOS |
| A local **OpenAI-compatible model server** | Exposes `/chat/completions`; [OMLX](https://github.com/jundot/omlx) ≥ 0.1 is the reference implementation (Apple-Silicon menu-bar app), LM Studio / Ollama / vLLM also work — preload `Qwen3.6-35B-A3B` (text) and `Qwen3-VL-8B` (vision) |
| [uv](https://docs.astral.sh/uv/) | Python dependency management (`pip install uv`) |
| **Python ≥ 3.12** | uv provisions a 3.12 venv per `mise.toml` |
| **Xcode** (Swift 6) + [XcodeGen](https://github.com/yonaskolb/XcodeGen) | Only to build the app from source (`brew install xcodegen`) |
| [ffmpeg](https://ffmpeg.org/) (`ffprobe` + `ffmpeg`) | Video metadata extraction and thumbnail generation (`brew install ffmpeg`) |

### Optional

- [mise](https://mise.jdx.dev/) — auto-manages the Python version (`mise.toml`)
- [Homebrew](https://brew.sh/) — to install ffmpeg / OMLX (or your chosen OpenAI-compatible server)

> ⚠️ **AI inference must run natively** — it cannot run inside a Docker container.

---

## Run from source (development)

> For day-to-day development. To just **use** CutFinder, build the native app with [`make app`](#get-started--make-app) instead.

### 1. Install dependencies

```bash
git clone <repo> && cd CutFinder
make setup                      # mise install + brew bundle (ffmpeg, xcodegen) + uv sync
```

> No mise? Run `brew install mise` first, or just `cd backend && uv sync` (pytest / mypy / ruff included).

### 2. Build and run the app

```bash
make mac
```

This generates the Xcode project, builds the **Debug** app and opens it. A Debug build skips provisioning and runs **this repo's `backend/.venv`** directly, so backend edits take effect on the next launch (服务 → 重启服务 restarts just the engine). You can also open `macos/CutFinder.xcodeproj` in Xcode after `xcodegen generate`.

Then configure the OpenAI-compatible connection and bind a library in the app, as in [Use it](#3-use-it) above. Alternatively export `OPENAI_BASE_URL` / `OPENAI_API_KEY` in your shell.

> **Priority** (high → low): **Settings global config** (`~/.cutfinder/config.json`) > **OS env vars**. Values saved in Settings always win; env vars only fill keys Settings hasn't set. (There is no `.env` file.)

### 3. Verify the server is ready

```bash
make check-openai               # checks that the text/vision models are loaded
# → OpenAI-compatible server OK — models: [...]
#   All required text/vision models are present.
```

> `make check-openai` resolves creds the same way the app does (`~/.cutfinder/config.json` > OS env vars).

### Running the engine alone (API work)

```bash
make backend                    # uvicorn --reload on http://localhost:5081
# or: cd backend && CUTFINDER_LIBRARY=/path/to/library uv run uvicorn cutfinder.api.app:app --reload --port 5081
```

Without a bound library the engine still starts, but library endpoints return 503 until one is bound.

### Download the models (optional pre-warm before first transcription)

```bash
make models                     # pre-download mlx-whisper large-v3-mlx + Demucs htdemucs
```

This pre-downloads the Whisper model and the Demucs `htdemucs` vocal-separation model into the project's **`models/` folder** (gitignored). After that, transcription / subtitle export runs fully offline.

You don't have to run this — models are **downloaded automatically on first use**: whisper into `models/whisper/`, Demucs into `models/demucs/`, and (when the **Qwen** speech engine is selected) Qwen3-ASR + ForcedAligner into `models/qwen/`. `make models` just warms the defaults ahead of time so the first run isn't slowed by a download. No path configuration needed.

---

## Testing

### Backend (pytest)

```bash
cd backend

uv run pytest tests/unit             # unit tests only (630, no external services, seconds)
uv run pytest -m integration         # integration tests (need a real OpenAI-compatible server / ffmpeg / sample clips)
uv run mypy cutfinder/               # type check (strict, clean)
uv run ruff check cutfinder/         # linting (clean)
```

Integration tests **auto-skip** when the OpenAI-compatible server / sample clips are missing — no false failures. To actually exercise the AI chain, configure the server connection (in the Settings UI or via env vars), then:

```bash
cd backend
uv run pytest -m integration
```

### Makefile shortcuts

```bash
make test-unit         # backend unit tests (fast, tests/unit, no external deps) — use this day to day
make test              # full backend (incl. -m integration; runs for real when the OpenAI-compatible server is configured, may be slow)
make test-integration  # only -m integration (needs ffmpeg + a configured OpenAI-compatible server)
make test-mac          # native UI tests (XCUITest); macOS asks once to allow UI automation
```

The native UI tests (`macos/CutFinderUITests/`) launch the Debug app against a throwaway home via `CUTFINDER_HOME`, so they never touch your real library or a running CutFinder.

### Known leftovers (don't affect running)

- In real integration runs, **visual/text tag text may mix Chinese and English** (a model/prompt characteristic of Qwen3-VL-8B / the text model, not an adapter bug); the structured result (description/summary + tags) is always valid.
- **AI summaries are non-deterministic** — calls to the OpenAI-compatible server use `temperature=0.7` (and the strict `json_schema` that made quantized models loop was dropped in favor of lenient parsing). Stable on clear footage; on edge clips with noisy/vague audio a summary may not be produced — the clip is still filed (status `partial`) and can be re-analyzed by hand.

---

## Docs

- [Architecture diagram `docs/architecture.svg`](./docs/architecture.svg) — one-page system map (PNG export: [`docs/architecture.png`](./docs/architecture.png))
- [Proposal `docs/proposal.md`](./docs/proposal.md) — goals, requirements, scope, tech choices
- [Detailed design `docs/detailed-design.md`](./docs/detailed-design.md) — modules, interfaces, data model, API, testing & deployment
- Native app source [`macos/`](./macos) — SwiftUI views, the API client, and the engine launcher; design tokens in `macos/CutFinder/Theme/Theme.swift`
- [Task list `docs/tasks/README.md`](./docs/tasks/README.md) — per-module tasks and overall progress
- [`CLAUDE.md`](./CLAUDE.md) — project constraints and architecture cheat-sheet for AI collaborators

> Brand art sources are in `branding/` (the macOS app icon is drawn by `branding/app-icon-macos.swift`).

---

## License

CutFinder is licensed under the [PolyForm Noncommercial License 1.0.0](./LICENSE).

It is **free for personal and other noncommercial use** — personal projects,
hobby and amateur use, research and study, and use by nonprofits, educational
institutions, and government organizations.

**Commercial use is not permitted** under this license. For a commercial
license, please open an issue on this repository or reach out via the
[author's GitHub profile](https://github.com/mercurynomercy).

Copyright © 2026 mercurynomercy.
