# CutFinder

<p align="center">
  <img src="branding/full-logo.png" alt="CutFinder logo" width="200"/>
</p>

## Example

<p align="center">
  <img src="docs/images/example.png" alt="CutFinder UI — thumbnail wall with date grouping, filters and detail panel"/>
</p>

> A local, offline tool that automatically classifies, tags, summarizes, and organizes your Vlog footage. Inspired by [Argus](https://github.com/discoposse/argus).

**中文文档 → [README-zh.md](./README-zh.md)**

CutFinder takes a pile of **A-roll** (clips with spoken narration — Chinese by default) and **B-roll** (pure visuals, no narration) and automatically **classifies, tags, summarizes, and thumbnails** every clip, so you can later find any shot by date, type, tag, or spoken line. Built for macOS (Apple Silicon) + Final Cut Pro workflows — **fully offline, all AI runs on your own machine.**

> ### ⚠️ Requires an Apple Silicon Mac (M1 or newer)
> CutFinder runs **only on M-series Macs**. Every model runs locally — the text/vision models via a local **OpenAI-compatible inference server** (OMLX is the reference implementation this project was built against, MLX-based; LM Studio, Ollama's OpenAI-compat endpoint, and vLLM also work) and `mlx-whisper` / Qwen3-ASR + ForcedAligner (speech, via Apple's MLX framework) are all **Apple-Silicon-only**. Intel Macs, Windows, and Linux are **not supported**.

---

## Get started — `make app`

CutFinder is a native **SwiftUI** Mac app (`CutFinder.app`, source in [`macos/`](./macos)). It runs the Python analysis engine in the background as a child process, and **installs everything it needs on first launch**. One command builds it.

> **One prerequisite lives outside the app:** a local **OpenAI-compatible model server** — [OMLX](https://github.com/jundot/omlx) is the reference implementation this project was built against (LM Studio, Ollama's OpenAI-compat endpoint, and vLLM also work). Install one and load `Qwen4-35B-A3B` — one multimodal model now serves both text and vision. CutFinder detects it on first run and **guides you if it's missing** — scanning / transcription / thumbnails still work without it; only A-roll summaries and B-roll tags need it.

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
5. **Rough cut & subtitles** — use Cut Assistance (⌘3) to chat your way to a rough cut in Final Cut Pro and then change its effects and cuts by asking, or export Final Cut Pro-native **iTT + SRT** subtitles for a finished cut (⌘4). **Cover generator** (⌘6) turns a finished cut into collage-style 16:9 covers, and the **effects library** (⌘7) shows every rough-cut effect with a preview and its own switch. The **sound library** (⌘8) holds your own sound effects.

> Prefer running from source (for development)? See [Run from source](#run-from-source-development) below.

---

## What it does

- **Native Mac app** — SwiftUI, light theme, an icon rail for the eight areas (素材库 / 任务队列 / 剪辑助手 / 字幕导出 / 后端日志 / 封面生成 / 特效库 / 音效库, ⌘1–⌘8) plus Settings (⌘,). Thumbnails load straight from disk; open / reveal / folder pickers are native.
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
- **Keyframe suggestions (cut points + highlight frames)** — for each clip, up to N ranked editing suggestions (default 3, configurable): **A-roll uses the text model over the transcript**, **B-roll uses Qwen4 over sampled frames**. Each suggestion carries in/out timecodes, a representative frame, and a one-line rationale. Suggestions can auto-queue after a scan (a Settings toggle, **off by default** since it's the most expensive step) or be generated on demand in the inspector; gallery cards show a "has suggestions" badge.
- **Subtitle export for finished cuts** — pick any edited video → re-transcribe with the configured speech engine (vocals isolated first to strip BGM) → export Final Cut Pro-native **iTT + SRT** into a folder you choose (source video stays read-only, subtitle language follows the AI output language, transcribe-only — no translation). With the Qwen engine, timestamps come from real forced alignment so cues stay accurate on long clips. The export shows a **live progress bar synced to the real backend progress** (vocal separation → transcription → AI line-breaking), and keeps running if you switch tabs.
- **Cut Assistance — make a rough cut by chatting (beta)** — describe the cut you want in chat (which footage, target length, video type, aspect ratio, style/rhythm) and a local Qwen text model drafts a precise, in/out-level **shot list** from your cataloged footage: chaptered by shooting date (by topic for 口播), cut according to the video type you choose. The screen has conversations on the left, the chat in the middle and a **Final Cut Pro** panel on the right (library, event and project, with the list of changes below). The assistant's notes and the things for you to handle (missing shots, unused footage) are shown in the chat below the reply that made the cut, and the shot list can be copied as Markdown. Scoping (dates / length / type / aspect) is parsed straight from your message (loose phrases such as 上周末 or 两三分钟 are read by the local model, and code validates the resulting dates and numbers), and generation runs **a scoped tool loop per shooting date** (the model deep-dives transcripts and peeks at B-roll frames only as needed) for reliability on local models, showing **live progress** (each turn's generation steps — per day, plus the review's comments and the notes they replaced — are saved with the session, so you can expand them later, after switching conversations or restarting). **It asks before cutting:** whatever you haven't said comes back as **one card** — footage dates (most recent shoot, last 7 days, or specific days, newest first with clip counts), length (3 / 5 / 10 minutes, unlimited, or typed such as 90 秒) and video type (vlog, 口播 / talking head, or 其他 / other with your own description such as 产品开箱); click or just type. For 口播 and 其他 the card also asks the **shot order within each day** — shooting time, or reordered by topic (preselected: topic for 口播, shooting time for 其他); a vlog is always in shooting order, and an order you already typed (口播，按顺序) isn't asked again. **Three cutting styles:** *vlog* tells the experience in shooting order with A-roll narration as the spine plus B-roll; each B-roll shot either **covers** the narration (the picture illustrates what is being said, the voice carries on) or **stands alone**; *口播* uses speaking footage only, drops flubs, filler and repeats, keeps the opening hook and the closing summary, drops whole minor passages when over length, chapters by topic and adds **no B-roll** unless you ask for it; *其他* decides structure from your description, led by narration where there is any. What you ask for in the chat overrides the style. The assistant can also pause mid-generation with a question; answering resumes that day's tool loop. Follow-up edits like "add a day" or "redo 5/3" **merge into** the existing shot list instead of replacing it, and a **critic review pass** (on by default) re-checks subjective quality and redoes the dates it flags. The prompt is built in and chosen by video type; generation options live in the **助手设置** (Assistance Settings) sheet. Read-only over the catalog — it never renders video. Once you have chosen a library and an event, every finished cut goes into Final Cut Pro as a **new project** (version 13 or later; the library may be open): standalone shots on the primary storyline, in order, as hard cuts, cover shots as **muted connected clips above the A-roll**, with a chapter marker per chapter (no transitions, music or subtitles). The project’s resolution and frame rate follow the format that holds the most shot time, and the project points at the same files the shot list records. **Still in beta and actively being improved.**
- **Cut Assistance — change the effects and the cut of a Final Cut Pro project by asking (beta)** — choose a project and say “1:30–1:46 加个特效”, “2:10 换成震屏”, “换一个” or “去掉 2:21 的特效” (English works too). If you name no effect, the local model picks one from what is said and seen there; one per range unless you ask for more. It always reads the latest version from Final Cut Pro and makes a **new project** (`name · 助手 v2`), so the original stays as it is and your grading, edits and titles are kept. It can't change subtitles or colour yet. Needs Final Cut Pro 13.
  - **Cutting** — “删掉 2:10 到 2:15”, “take 2 seconds off the end of clip 3”, “split at 1:10”, “move clip 5 to the beginning”, several at once if you like. You first get a list: the words that go, whether a cut falls in the middle of a sentence, and what else is affected. Play a cut, leave some out, and **nothing happens until you press Apply**. Later footage closes up, captions and connected clips follow, and music plays through. Effects a cut runs into are taken out whole, and you are asked whether to add them again; no effect is ever added by itself after a cut. Clips can be made shorter, not longer, and it can't find slips or pauses by content yet.
  - **Pictures** — choose, paste or drop up to 4 screenshots; the local vision model finds the closest effect in the library. If none is close it says so and leaves the project alone. Movement such as a screen shake can't be seen in a still, so ask for it by name. A brand-new effect still needs renderer code and original artwork.
  - **Several at once** — “add big eyes, rain and a caption: so good at 1:30” puts them on top of each other, and “add stars at 1:30” goes on top of what is there. This only happens for effects you name, and only one line of words is kept. Effects that move the picture or enlarge the person (zooms, shakes, the big heads, the freeze frame) can't be combined with others, because those would miss the face; the assistant says so.
  - **What was left out** — below the finished cut, every day has a card with its notes and the **A-roll that was not used**: picture, time, what is said, and a reason per clip, written by the local model after the cut from the words alone (so go by the words and pictures; a reason that does not fit is marked). Clips worth a second look come first, repeats can be played next to the clip that was kept, and clip names in the notes play the clip. “Add back” puts a clip into the rough cut at its shooting time and changes no other shot; the result goes to Final Cut Pro as a new project, or into the current project with your changes there kept (the places are listed for you to confirm). For older cuts, “Write the Reasons” adds them later. Unused B-roll is not listed.
  - **Your own sounds** — “add the 偷袭 sound at 1:30”, “a fitting sound where I say 太贵了”, then “quieter”, “half a second later”, “another one” or “remove it”. The sounds come from your sound library (⌘8), at an even loudness. Nothing is added unless you ask, and rough cuts don't use them. A sound that a cut runs into is taken out, and the assistant asks whether to add it again. A reaction with a picture (“add nice at 1:30”) covers the whole frame for its second or two while the talking goes on; “sound only” leaves the picture out. A card (“put the 五小时后 card before clip 3”) goes between two clips and makes the video longer, so it is listed for you to confirm first.
  - **Another sound for an effect** — “from now on use 偷袭 for 乌云” (or the 声音 menu on its card in the effects library) replaces that effect's own sounds wherever it is added from then on, rough cuts included. Projects that exist change only when you say so: the assistant lists where the effect is and asks. “2:34 推镜的声音换成偷袭” changes just that one, and “乌云恢复原来的声音” goes back.
  - **Changing an effect that is there** — “drop the caption of the effect at 2:21”, “change its caption to …”, “only the stars, behind the person” (new effects are several videos in Final Cut Pro: 闪亮大眼 is the eyes, the stars and the caption, and each can be deleted, moved, scaled or shortened on its own; 紫色思考云 and others that are one thing stay in one piece, and effects from before this change can only be swapped or removed as a whole. So far only the stars can go behind the person. Nine of the parts, such as the eyes, the stars, the cloud and the rain, can also be added by themselves by name: “add stars at 1:30”; rough cuts never use them). Everything not mentioned stays as it is. The plain caption effect 花字 is just a line of words, and its colour is yours to choose (“add a pink caption: so good”, “make it white”). The colour of other effects, and size, position, timing, length and whom it follows can't be changed yet: the assistant says so and lists what it can do, without making a new version or swapping in another effect.
  - **Memory** — say “记住：vlog 一般 5 分钟左右” or “以后不要用震屏” and it is kept for later rough cuts and effects; the 记忆 button lets you view, edit and delete entries. Stored only on this Mac in `~/Library/Application Support/CutFinder/assistant-memory.json` and shared by all libraries.
  - **No limits by default** — tool rounds, frame inspections and what is sent to the model are unlimited; one model reply may be 65536 tokens, thinking included. All can be changed in Assistance Settings. Thinking follows Reasoning effort in Settings.
- **Capture-date display** — both thumbnail cards and the inspector show each clip's capture time (embedded capture time preferred, falling back to file creation time).
- **Task queue management** — a dedicated Task Queue page lists every scan / re-analyze job, with delete, retry-failed, and global pause/resume; scanning prompts you when the queue is paused. A running scan/keyframe job shows a progress strip under the library, and the rail's 任务队列 icon carries an activity dot.
- **Progress re-attaches** — the subtitle export and Cut Assistance re-attach to work still running in the engine after you switch tabs or relaunch the app, so you don't have to re-trigger anything.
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

CutFinder has two processes: a **native SwiftUI app** (`macos/CutFinder/`) and a **local Python engine** (`backend/cutfinder/`, FastAPI + uvicorn) that the app launches as a child process. They talk over REST and SSE on `127.0.0.1`. All AI inference stays on the machine. Text and vision go to a local OpenAI-compatible server. Speech, VAD and vocal separation run inside the engine process.

```
┌─ Native app (SwiftUI, macos/CutFinder) ─────────────────────────────────────────┐
│  Views (Library · Jobs · Cutplan · Subtitles · Logs · Settings)                 │
│  AppState / CutplanModel / SubtitlesModel  ──  APIClient (async URLSession)     │
│  BackendManager: spawns uvicorn on a free port ≥5080, parent-PID watchdog,      │
│                  health polling, first-run provisioning (Runtime.swift)         │
└──────────────────────────────┬──────────────────────────────────────────────────┘
                               │ HTTP REST /api/*  +  SSE /api/jobs/{id}/events
┌─ API layer (FastAPI, thin) ──┴──────────────────────────────────────────────────┐
│  api/app.py  create_app() → LibraryContext (rebindable at runtime)              │
│  routes.py · library_routes.py · settings_routes.py · cut_routes.py · schemas   │
└──────────────────────────────┬──────────────────────────────────────────────────┘
┌─ Services / orchestration ───┴──────────────────────────────────────────────────┐
│  pipeline/worker.py        WorkerQueue: one asyncio worker, jobs + SSE fan-out  │
│  pipeline/scanner.py       walk folders, fingerprint, dedup → ClipCandidate     │
│  pipeline/orchestrator.py  per-clip pipeline, reanalyze, keyframes, orphans     │
│  pipeline/subtitle_exporter.py   re-transcribe a finished cut → iTT / SRT      │
│  pipeline/cutplan_service.py + cutplan/*   rough-cut director · Cut Assistance │
└──────────────────────────────┬──────────────────────────────────────────────────┘
                               │ depends only on Protocols (ports/*)
┌─ Adapters (adapters/*) ──────┴──────────────────────────────────────────────────┐
│  ffprobe/ffmpeg · Pillow(+HEIF) · Silero VAD · Demucs · mlx-whisper ·           │
│  Qwen3-ASR + ForcedAligner (mlx-audio) · OpenAI-compatible text/vision/agent ·  │
│  SQLite (catalog + FTS5, cut sessions) · filesystem library writer              │
└─────────────────────────────────────────────────────────────────────────────────┘
```

Every external dependency sits behind a `Protocol` in `ports/`. The orchestrator, director and exporter depend only on those interfaces, so you can swap any adapter and unit-test each service with fakes (`tests/fakes`). `api/app.py::_build_into` is the only place that builds the real adapters. Full design: [`docs/detailed-design.md`](./docs/detailed-design.md).

### Source layout

```
backend/cutfinder/
├── domain/        Pydantic models + enums: Clip, ClipSummary, Tag, Segment, Transcript,
│                  AnalysisResult, Job, RollType(A/B/photo), Source(auto/manual), ClipStatus…
├── ports/         Protocols: MetadataProbe, ThumbnailMaker, FrameExtractor, SpeechDetector,
│                  Transcriber, VocalSeparator, CueSegmenter, Summarizer, VisionTagger,
│                  LibraryWriter, CatalogRepository; cutplan.py: FootageRetriever,
│                  BrollInspector, LLMAgentClient, CutSessionStore
├── adapters/      Concrete implementations of the ports (table below)
├── pipeline/      scanner · orchestrator · worker · subtitle_exporter · cutplan_service
├── cutplan/       director (tool loop) · prompts · preflight · request_parse · format
├── subtitle/      pure SRT / iTT (TTML) renderers
├── api/           FastAPI app factory + routers + request/response schemas
├── config.py      env + ~/.cutfinder/config.json (global) + <library>/.cutfinder/config.json
├── localdate.py   single definition of a clip's local "shooting day"
└── logbuffer.py   in-memory ring buffer behind GET /api/logs

macos/CutFinder/
├── App/           CutFinderApp (menu commands ⌘1–5, ⌘R, ⌘F…), AppState (library, filters,
│                  selection, job polling), CutplanModel, AppLanguage (zh/en), DebugHooks
├── Backend/       BackendManager (child engine lifecycle), Runtime (paths, shell, provisioning)
├── API/           APIClient (REST calls), Models (Codable DTOs, ISODate.dayKey)
├── Theme/         colors, card + button styles
├── Resources/     Localizable.xcstrings (zh/en), assets, Info.plist, entitlements
└── Views/         Rail · Library (LibraryView, ClipCard, FilterSidebar) · Detail (ClipInspector)
                   · Jobs · Cutplan (CutplanView, CutplanSettingsSheet) · Subtitles · Logs
                   · Settings · Setup (BackendStatusView, LibraryOnboardingView) · Common
```

### Feature → module map

#### App shell & engine lifecycle

| Feature | Native app | Engine |
|---|---|---|
| Launch and own the engine | `Backend/BackendManager.swift`: picks a free port from 5080, runs `uvicorn cutfinder.api.app:app` under a Python watchdog that exits when `CUTFINDER_PARENT_PID` dies, then polls health | `api/app.py::create_app` |
| First-run provisioning (release `.app`) | `Backend/Runtime.swift`: syncs the bundled payload to Application Support and runs `uv sync` with an augmented PATH | — |
| Startup / error screen | `Views/Setup/BackendStatusView.swift` | — |
| Navigation (5 areas + Settings) | `Views/Rail/IconRail.swift`, `Views/RootView.swift`, `App/AppState.swift` (`NavTab`) | — |
| UI language zh/en | `App/AppLanguage.swift` + `Resources/Localizable.xcstrings` | `ui_language` pref; bilingual prompts and messages (`cutplan/prompts.py::message`) |
| Live backend logs | `Views/Logs/LogsView.swift` (polls by `seq`) | `logbuffer.py` `RingBufferHandler` → `GET /api/logs` |

#### Library binding & configuration

| Feature | Module(s) |
|---|---|
| Bind or switch the library at runtime (no restart) | `LibraryOnboardingView` / `FilterSidebar` → `POST /api/library` (`api/library_routes.py`) → `api/app.py::_build_into` rebuilds repo, orchestrator, worker and director in a mutable `LibraryContext` and saves the choice to `~/.cutfinder/active_library`. `CUTFINDER_LIBRARY` overrides it for one run without saving |
| Settings (AI server, models, speech engine, folders, toggles) | `Views/Settings/SettingsView.swift` → `GET/PUT /api/settings` (`api/settings_routes.py`) → `config.py`. Machine-global keys (`_GLOBAL_KEYS`, `_GLOBAL_PREF_KEYS`: endpoint/key, speech engine, Whisper/Qwen models, vocal separation, auto-keyframes, UI language, model folder) go to `~/.cutfinder/config.json`. Everything else is per-library `Prefs` in `<library>/.cutfinder/config.json` |
| "Test connection" | `POST /api/settings/openai/test` → `adapters/openai_check.py::check_openai_compat` (lists model ids, flags missing text/vision models) |
| Model folder + download state, paste HF links | `GET /api/models/status`; `config.py::models_root`, `normalize_hf_repo` |
| Native folder/file pickers, open / reveal in Finder | `POST /api/pick-folder`, `/api/pick-file`, `/api/open` (`api/routes.py`) |

#### Scan & per-clip analysis (the ingest pipeline)

| Step | Module(s) |
|---|---|
| Start a scan (⌘R) | `AppState` → `POST /api/scan` → `WorkerQueue.enqueue_scan` |
| Walk source folders, skip hidden files, dedup by fingerprint `sha256(size ‖ first 4 MiB)` | `pipeline/scanner.py::Scanner` + `CatalogRepository.exists_fingerprint` |
| Metadata (duration, resolution, fps, audio, embedded capture time → file birth time fallback) | `adapters/ffmpeg_probe.py::FfmpegProbe` (video), `adapters/pillow_image.py::PillowImageProbe` (photos, EXIF, HEIC via `pillow-heif`) |
| Thumbnail | `adapters/ffmpeg_media.py::FfmpegThumbnailMaker`, `PillowThumbnailMaker` (photos) → `.cutfinder/thumbnails/` |
| A/B classification (speech ratio ≥ `vad_threshold`) | `adapters/silero_vad.py::SileroSpeechDetector` |
| A-roll: optional vocal isolation (`vocal_separation`, off by default) | `adapters/demucs_separator.py::DemucsSeparator` (htdemucs, MPS; on failure falls back to raw audio) |
| A-roll: transcription (engine chosen by `transcription_engine`) | `adapters/mlx_whisper.py::MlxWhisperTranscriber` **or** `adapters/qwen_transcriber.py::QwenTranscriber`: VAD chunks (`qwen_max_chunk_s`) → Qwen3-ASR → ForcedAligner → drop repetition loops and unaligned "piles" → group/merge cues |
| A-roll: Chinese/English summary + tags | `adapters/openai_text.py::OpenAITextSummarizer` (prompts in `text_prompts.py`, lenient JSON via `_jsonparse.py`) |
| B-roll: frame sampling + visual description + tags | `FfmpegFrameExtractor.extract` → `adapters/openai_vision.py::OpenAIVisionTagger` (base64 frames; prompts in `vision_prompts.py`) |
| Photo: description + tags | JPEG preview → `OpenAIVisionTagger` (no transcript/keyframes) |
| Persist metadata, analysis, tags, transcript | `adapters/sqlite_repo.py::SqliteRepository` (`upsert_clip`, `update_analysis`, `save_transcript`) |
| Copy into `<library>/YYYY-MM-DD/{A-roll,B-roll,photos}/` as `A-0001.ext` / `B-…` / `photo-…` | `adapters/fs_library.py::FsLibraryWriter.copy_into` (`shutil.copy2`, restores birth time via `setattrlist`, checks size). The day comes from `localdate.py::local_day` |
| Error isolation (`partial` / `error` status, clip still filed) | `pipeline/orchestrator.py::Orchestrator.process_clip` wraps each step |
| Progress events | `Orchestrator.progress_callback` → `WorkerQueue` → SSE |

#### Browse, search & correct

| Feature | Native app | Engine |
|---|---|---|
| Thumbnail wall grouped by local capture date | `Views/Library/LibraryView.swift`, `ClipCard.swift`; day key `API/Models.swift::ISODate.dayKey` (matches `localdate.py`) | `GET /api/clips`, `GET /api/clips/{id}/thumbnail` |
| Filter by type / date / tag, sort | `Views/Library/FilterSidebar.swift`, `AppState.ClipFilter` | `GET /api/clips` → `SqliteRepository.query_clips(ClipFilter)` |
| Full-text search (filename, summary, description, tags, transcript) | `SearchField` (⌘F) | `GET /api/search` → FTS5 (`SqliteRepository.search`) |
| Inspector: summary, transcript, paths, keyframes | `Views/Detail/ClipInspector.swift` | `GET /api/clips/{id}` |
| Edit tags (saved as `Source.MANUAL` and kept across re-analysis) | `ClipInspector` | `PUT /api/clips/{id}/tags`, `PATCH /api/clips/{id}` |
| Fix the A/B verdict (moves and renames the copy) | `ClipInspector` | `PATCH /api/clips/{id}/roll` → `correct_roll` + `FsLibraryWriter.recategorize` + `set_library_path` |
| Re-analyze one clip | `ClipInspector` | `POST /api/clips/{id}/reanalyze` → `Orchestrator.reanalyze` |
| Clean up deleted copies (orphans) | Settings → Maintenance | `GET/POST /api/library/orphans[/delete]` → `Orchestrator.find_orphaned_clips` / `delete_clips` (skipped if the library is unreachable) |

#### Keyframe suggestions

| Feature | Module(s) |
|---|---|
| On-demand or batch | `POST /api/clips/{id}/keyframes`, `POST /api/keyframes` → `WorkerQueue` (`kind="keyframes"`) → `Orchestrator.recommend_keyframes` |
| Auto-queue after a scan (`keyframe_auto`, off by default) | `WorkerQueue`, after a scan job finishes |
| A-roll: cut points from the transcript | `OpenAITextSummarizer.recommend_cuts(segments, n)` |
| B-roll: highlight frames from sampled frames | `OpenAIVisionTagger.recommend_keyframes` |
| Representative frame per suggestion | `FfmpegFrameExtractor.grab_at` → `.cutfinder/keyframes/`, served by `GET /api/clips/{id}/keyframes/{rank}/image` |
| Storage | `SqliteRepository.save_keyframes` / `get_keyframes` / `clip_ids_without_keyframes` |

#### Subtitle export (finished cuts)

| Feature | Module(s) |
|---|---|
| UI + live progress (re-attaches after tab switch or relaunch) | `Views/Subtitles/SubtitlesView.swift` (`SubtitlesModel`) → `POST /api/subtitles/export`, `GET /api/subtitles/{job_id}` (stage + fraction), `/reveal`, `GET /api/subtitles/model-ready` |
| Job | `WorkerQueue` (`kind="subtitle"`, stages: separate → transcribe → segment) |
| Re-transcribe (always with vocal separation) | `pipeline/subtitle_exporter.py::SubtitleExporter` → the configured `Transcriber` + `DemucsSeparator`. tqdm progress bridged by `adapters/_progress.py::patch_tqdm` |
| AI line breaking (Qwen engine) | `adapters/llm_segmenter.py::OpenAICueSegmenter` + `adapters/llm_cues.py` (windows the aligned tokens, maps the LLM's `|` marks back to token boundaries) |
| Render iTT (FCP-native TTML) + SRT, never overwrite | `subtitle/format.py::to_itt` / `to_srt` / `enforce_min_duration`; `_non_overwriting_path` |

#### Cover generator (finished cuts)

Pick a finished video (read-only), optionally type a title and subtitle, and get 1–10 collage covers: scenic background, everyone in the chosen shot cut out (up to 3 people, each with a white outline), three polaroid insets and a tilted Chinese title, as 1280×720 and 2560×1440 PNG + JPG (each under 2 MB; 2560×1440 is upscaled from 1080p footage). Missing titles are written by the text model from a transcription of the video. Needs `swiftc` (Xcode Command Line Tools): the Vision helper is compiled on first use into `~/Library/Caches/CutFinder/`, where the last few renders also live.

| Feature | Where |
|---|---|
| UI, progress, preview, export | `Views/Covers/CoversView.swift` → `POST /api/covers`, `GET /api/covers/{job_id}`, `/export` |
| Job | `WorkerQueue` (`kind="cover"`; stages: sample → ocr → vision → transcribe → titles → cutout → compose) |
| Orchestration, frame filtering, naming | `pipeline/cover_generator.py::CoverGenerator` over `ports/cover.py` |
| OCR + per-person masks (macOS Vision) | `adapters/vision_helper.py`, `adapters/swift/cover_vision.swift` |
| Frame rating + titles / collage layout | `adapters/openai_cover.py` / `adapters/pillow_cover.py` |

#### Cut Assistance (beta)

| Feature | Module(s) |
|---|---|
| Chat UI, question card, director's notes, Final Cut Pro panel | `Views/Cutplan/CutplanView.swift`, `QuestionCard.swift`, `DirectorNotes.swift`, `ProjectPanel.swift`, `App/CutplanModel.swift` |
| Generation options | `Views/Cutplan/CutplanSettingsSheet.swift` → `cut_*` prefs |
| Director prompt (built in: common part + one per video type, zh/en) | `cutplan/prompts.py` (`DIRECTOR_PROMPT_*`, `TYPE_PROMPTS_*`), `CutDirector._staged_system_prompt` |
| Sessions, messages, plans | `api/cut_routes.py` → `adapters/sqlite_cutplan.py::SqliteCutSessionStore` (`cut_sessions` + messages + plans, cascade delete; interrupted sessions reset on bind) |
| One conversation turn (as a background job) | `WorkerQueue` (`kind="cutplan"`) → `pipeline/cutplan_service.py::CutPlanService.handle` (loads history and stored request, runs the director, saves messages, plan and title) |
| Pull dates / length / type / aspect out of free text | `cutplan/request_parse.py::parse_request_fields` (plain Python; merged over remembered params on follow-up turns), then `cutplan/interpret.py` (local model for loose phrases, validated in code) |
| Ask before cutting (dates / length / video type / shot order, one card) | `cutplan/preflight.py::check_preflight` → `PendingClarification`. `CutDirector.resume_day` continues from the paused day |
| Per-shooting-day generation | `cutplan/director.py::CutDirector.generate`. `mode="agent"`: a tool loop per day (`search_footage`, `get_clip_detail`, `inspect_broll`, `emit_plan`). Falls back to `staged` (one prompt per day with the full context in a token budget). Python does all timeline math, clamping and the decision to stop (no round limit by default; it ends after a few rounds without progress). Shot order within a day comes from the request (`order`): shooting time or by topic |
| Footage tools for the agent (read-only) | `adapters/sqlite_footage.py::CatalogFootageRetriever`, `adapters/broll_inspector.py::CatalogBrollInspector` (live Qwen4 look at B-roll frames) |
| LLM calls with tools | `adapters/openai_agent.py::OpenAIAgentClient` (`run`, `complete`, `count_tokens`) |
| Follow-up edits merge into the existing plan; optional critic pass | `CutDirector._seed_merged`, `_apply_critic` / `_critique` (`cut_critic_enabled`, on by default) |
| vlog / 口播 / 其他 footage and order rules | `CutDirector._footage`, `director.py::_order` |
| Director defaults | 65536 tokens per model reply (thinking included), no limit on the catalog, tool rounds or B-roll frame inspections, critic on; values already saved in the library's `config.json` take priority |
| Markdown shot list | `cutplan/format.py::to_shotlist_markdown` |
| Reading and writing Final Cut Pro libraries | `adapters/fcp_library.py`, `cutplan/fcp_timeline.py`, `cutplan/fcp_edit.py`, `pipeline/cut_export.py` |
| Cutting from the chat | `cutplan/cut_requests.py` (times and clip numbers → exact places), `cutplan/fcp_cut.py`, `pipeline/assist_cuts.py` (the list to confirm), `adapters/cut_preview.py`, `Views/Cutplan/EditListCard.swift` |
| Changing effects from the chat | `pipeline/assist_service.py`, `cutplan/assist_parse.py`, `adapters/openai_assist.py` (also matches pictures, using `LOOKS` in `effects/catalog.py`) |
| The assistant's memory | `adapters/assistant_memory.py`, `cutplan/habits.py`, `api/memory_routes.py`, `Views/Cutplan/MemorySheet.swift` |
| Variety-show effects (`cut_effects_enabled`, on by default) | After the shot list is done, `pipeline/effects_service.py::EffectsService`: `adapters/openai_effects.py` picks moments from the words and the picture, `effects/placement.py` decides position and density, `adapters/effect_renderer.py` renders transparent overlays into `<library>/<date>/effects/<clip>/`, `cutplan/fcpxml.py` adds them to the export. The 28 built-in effects are in `effects/catalog.py`; the library is `~/Library/Application Support/CutFinder/effects/library/`, split into `builtin/` (refreshed with the app) and `custom/` (never changed). The effects library page (⌘7) switches single effects off; that is kept in `effects/disabled.json`, so app updates leave it alone |

#### Jobs, queue & progress

| Feature | Module(s) |
|---|---|
| Single sequential worker (one model workload at a time) | `pipeline/worker.py::WorkerQueue`: an `asyncio.Queue` of `clip` / `reanalyze` / `keyframes` / `subtitle` / `cutplan` items; blocking work runs off the event loop |
| Job records, failed items, retry | `SqliteRepository` jobs tables (`create_job`, `update_job`, `record_failed_item`); `POST /api/jobs/{id}/retry` re-queues failed items |
| Pause / resume / delete; resume after restart | `POST /api/jobs/pause`, `/resume`, `/{id}/resume`, `DELETE /api/jobs/{id}`; `reset_interrupted_jobs` marks unfinished jobs `paused` when the library is bound |
| Real-time progress | `GET /api/jobs/{id}/events` (SSE via `_EventStream`) + polling in `AppState`; `Views/Jobs/JobsView.swift`, `ActivityStrip` under the library, activity dot on the rail |
| Release idle speech models | `_release_idle_models` in `api/app.py` (`MlxWhisperTranscriber.unload_cache`, `QwenTranscriber.unload_cache`, `DemucsSeparator.unload`) |

### Storage layout

```
~/.cutfinder/
├── config.json              machine-global: endpoint/key, model names, speech engine, UI language…
└── active_library           last bound library path
<library>/
├── YYYY-MM-DD/A-roll/A-0001.mov  ·  B-roll/B-0001.mp4  ·  photos/photo-0001.heic
└── .cutfinder/
    ├── config.json          per-library Prefs (source folders, thresholds, frame counts, cut_* …)
    ├── catalog.sqlite       clips · tags · transcripts · keyframes · jobs · FTS5 · cut sessions (WAL)
    ├── thumbnails/          one JPEG per clip
    └── keyframes/           representative frame per keyframe suggestion
<repo>/models/ (or models_dir)   whisper/ · qwen/ · demucs/ weights, downloaded on first use
```

### Model serving

| Purpose | Model | How it runs |
|---|---|---|
| A-roll summary/tags (text) | `Qwen4-35B-A3B` | Local OpenAI-compatible server (`/chat/completions`) |
| B-roll visual recognition (vision) | `Qwen4-35B-A3B` | Same server, frames sent as base64 |
| Photo description + tags (vision) | `Qwen4-35B-A3B` | Same server, a JPEG preview of the photo sent as base64 |
| A-roll speech transcription | **Speech engine, selectable in Settings:** `mlx-whisper` (default `mlx-community/whisper-large-v3-mlx`) **or** Qwen3-ASR + ForcedAligner (`mlx-community/Qwen3-ASR-1.7B-8bit` + `Qwen3-ForcedAligner-0.6B-8bit`) | Separate local process (the server does not serve audio) |
| A/B speech detection | Silero VAD | Local |
| Vocal separation (strip BGM before transcribing) | Demucs (`htdemucs`, ~80 MB) | Local (torch/MPS); isolates vocals, then transcribes |

Text and vision are served by a local OpenAI-compatible server — any server that exposes the standard `/chat/completions` API works. [OMLX](https://github.com/jundot/omlx) is the reference implementation this project was built against (Apple-Silicon inference server, menu-bar app); LM Studio, Ollama's OpenAI-compat endpoint, and vLLM are also fine. **One multimodal model — `Qwen4-35B-A3B` by default — now serves both text and vision.** The `text_model` / `vision_model` settings stay separate (both default to the same model) in case you ever want to point them at different models. The server handles load/unload and memory (LRU eviction, model pinning, per-model TTL).

**Speech engine (Settings → Speech engine).** One choice governs *all* A-roll speech work — catalog transcription, keyframe reasoning, and subtitle export:
- **Whisper** — `mlx-whisper` large-v3. Solid for English.
- **Qwen3-ASR + ForcedAligner** (recommended for Chinese / zh-en mixed audio) — Qwen3-ASR transcribes far more accurately than whisper on Chinese, and the ForcedAligner gives real per-character timestamps, so subtitles stay correctly timed to the end of long clips (whisper's timing drifted on long footage). Audio is split at silences (Silero VAD) into chunks (default 60s, max 300s — the aligner can only timestamp ~400s per chunk) so it scales to arbitrarily long video. Both models run locally via `mlx-audio` (the OpenAI-compatible server can't serve the aligner over HTTP — no text param on `/audio/transcriptions`).

Background music mixed into footage gets transcribed as garbage or triggers Whisper hallucinations. Before transcribing, [Demucs](https://github.com/adefossez/demucs) isolates the vocal stem and drops the accompaniment. **Subtitle export (finished cuts) always separates**; the **A-roll ingest pipeline has a `vocal_separation` toggle, off by default** (raw footage usually has no added music). On separation failure it falls back to the raw audio so transcription never breaks.

> ⚠️ The model names must match exactly the ids your server has loaded. The default text and vision model is `Qwen4-35B-A3B`; if your server exposes a suffixed id, change `text_model` / `vision_model` in Settings or in `<library>/.cutfinder/config.json`.

---

## Requirements

### Required

| Dependency | Notes |
|------|------|
| **macOS + Apple Silicon** | AI inference needs the Metal GPU — cannot run in Docker / x86 macOS |
| A local **OpenAI-compatible model server** | Exposes `/chat/completions`; [OMLX](https://github.com/jundot/omlx) ≥ 0.1 is the reference implementation (Apple-Silicon menu-bar app), LM Studio / Ollama / vLLM also work — preload `Qwen4-35B-A3B` (one multimodal model for text + vision) |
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

- In real integration runs, **visual/text tag text may mix Chinese and English** (a model/prompt characteristic of Qwen4-35B-A3B, not an adapter bug); the structured result (description/summary + tags) is always valid.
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
