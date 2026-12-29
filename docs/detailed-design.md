# CutFinder 详细设计文档（Detailed Design）

> 配套需求文档：[`docs/proposal.md`](./proposal.md)。本文件把需求拆成可独立开发、独立测试的模块，给出每个模块的职责、接口、输入输出、依赖与测试方式。
> - **范围**：proposal v1 完整（含增强功能）。

---

## 1. 设计目标与原则

1. **模块强隔离、可独立测试**：每个模块只做一件事，通过明确接口通信，能脱离其他模块单独测。
2. **外部重依赖全部藏在接口后面**：ffmpeg/ffprobe、Silero VAD、mlx-whisper/Qwen3-ASR+ForcedAligner、本地 OpenAI 兼容服务端（文本+视觉）都通过 Python `Protocol` 抽象，业务逻辑只依赖接口，测试时注入假实现（fake/mock），不碰真实模型、不跑真实视频。
3. **界面与引擎分离**：后端 FastAPI 引擎提供 REST（+ SSE），原生 SwiftUI App 只通过本机 HTTP 与之通信，两端可各自独立开发与测试。
4. **继承 proposal 的四条硬约束**：原文件只读、拍摄时间永不改、全本地离线、扫描幂等。

---

## 2. 总体架构

分层架构，依赖方向**自上而下、单向**（上层依赖下层接口，下层不知道上层）：

```
┌─────────────────────────────────────────────────────────┐
│  原生 macOS App (SwiftUI, macos/)                         │
│  素材库(缩略图墙/筛选/搜索/详情) · 任务队列 · 剪辑助手 ·    │
│  字幕导出 · 后端日志 · 设置；托管引擎子进程               │
└───────────────────────────┬─────────────────────────────┘
                            │ HTTP (REST)，127.0.0.1
┌───────────────────────────▼─────────────────────────────┐
│  API 层 (FastAPI)  ── 薄，只做路由/校验/序列化            │
│  routes: footage, jobs, cutplan, subtitles, settings     │
└───────────────────────────┬─────────────────────────────┘
                            │ 调用
┌───────────────────────────▼─────────────────────────────┐
│  编排层                                                   │
│  Pipeline Orchestrator — per-clip 流水线(纯逻辑，注入接口) │
│  Worker + Job Queue — asyncio.Queue + SSE 进度事件        │
│  CutPlanService — 初剪导演服务(注入 cutplan port)          │
│  SubtitleExporter — 字幕导出独立工具                       │
└───────────────────────────┬─────────────────────────────┘
              ┌─────────────┼──────────────┐
              ▼             ▼              ▼
┌───────────────┐ ┌─────────────────┐ ┌────────────────────┐
│ 领域模块       │ │ Catalog/CutPlan  │ │ 适配器层(外部依赖)  │
│ Scanner       │ │ 仓储             │ │ MetadataProbe      │
│ Classifier    │ │ (SQLite CRUD+FTS5│ │ ThumbnailMaker     │
│ LibraryWriter │ │  + CutPlan CRUD) │ │ FrameExtractor     │
│ (纯逻辑)      │ └─────────────────┘ │ SpeechDetector       │
└───────────────┘                     │ Transcriber          │
                                    │ Summarizer (OpenAI兼容) │
                                    │ VisionTagger(OpenAI兼容)│
                                    │ VocalSeparator(Demucs) │
                                    │ BrollInspector(OpenAI兼容/│
                                    │    Qwen4)              │
                                    │ CutPlanDirector(OpenAI兼容/│
                                    │    Qwen4)              │
                                    └────────────────────┘
                                          │ 真实实现
                      ffmpeg/ffprobe · Silero · mlx-whisper/Qwen3-ASR+ForcedAligner · OpenAI兼容服务端
```

**关键点**：编排层、领域模块、仓储都只依赖「适配器接口」，不依赖具体实现。测试时用假适配器替换，因此整条流水线可在毫秒级、无外部依赖下跑通。

### 建议的代码结构

```
cutfinder/
├── mise.toml                    # 钉死 Python 版本
├── Brewfile                     # 系统依赖(ffmpeg, xcodegen)
├── Makefile                     # setup/mac/models/check-openai/test/backend/app
├── backend/
│   ├── pyproject.toml + uv.lock # uv 管理依赖
│   ├── cutfinder/
│   │   ├── config.py            # 配置模型与读写(pydantic-settings)
│   │   ├── logbuffer.py         # 日志缓冲(异步收集，批量写入)
│   │   ├── domain/              # 纯领域模型(dataclass/pydantic)，无 IO
│   │   │   ├── models.py        # Clip, VideoMetadata, Transcript, Tag, Job...
│   │   │   └── enums.py         # RollType, Source, JobStatus...
│   │   ├── ports/               # 接口(Protocol)定义 —— 隔离的核心
│   │   │   ├── probe.py         # MetadataProbe: ffprobe parsing
│   │   │   ├── media.py         # ThumbnailMaker, FrameExtractor: ffmpeg/Pillow
│   │   │   ├── speech.py        # SpeechDetector, Transcriber: Silero VAD + mlx-whisper/Qwen3-ASR
│   │   │   ├── ai.py            # Summarizer, VisionTagger: OpenAI-compatible client
│   │   │   ├── library.py       # LibraryWriter: shutil.copy2, date/type directory
│   │   │   ├── repository.py    # CatalogRepository: SQLite CRUD + FTS5
│   │   │   └── cutplan.py       # CutPlanDirector: 初剪导演工具接口
│   │   ├── adapters/            # 接口的真实实现(碰外部依赖)
│   │   │   ├── ffmpeg_probe.py  # MetadataProbe → ffprobe JSON parsing
│   │   │   ├── ffmpeg_media.py  # ThumbnailMaker, FrameExtractor → ffmpeg CLI
│   │   │   ├── silero_vad.py    # SpeechDetector → Silero VAD model
│   │   │   ├── mlx_whisper.py   # Transcriber → mlx-whisper large-v3
│   │   │   ├── qwen_transcriber.py  # Transcriber → Qwen3-ASR + ForcedAligner
│   │   │   ├── demucs_separator.py  # VocalSeparator → Demucs htdemucs (torch/MPS)
│   │   │   ├── openai_text.py   # OpenAI client → text model (Qwen4) via OpenAI-compatible server
│   │   │   ├── openai_vision.py # OpenAI client → vision model (Qwen4) via OpenAI-compatible server
│   │   │   ├── openai_agent.py  # 初剪 Agent client: 工具调用/健康检查
│   │   │   ├── openai_check.py  # 服务端就绪时检查(make check-openai)
│   │   │   ├── broll_inspector.py # B-roll 视觉勘察(初剪用，复用 vision)
│   │   │   ├── fs_library.py    # LibraryWriter → shutil.copy2, rename
│   │   │   ├── sqlite_repo.py   # CatalogRepository → SQLite + FTS5
│   │   │   ├── sqlite_footage.py  # Footage CRUD (照片专用)
│   │   │   ├── sqlite_cutplan.py  # CutPlan CRUD (初剪导演用)
│   │   │   ├── pillow_image.py  # Photo probe: HEIC/JPG/PNG Pillow processing
│   │   │   ├── _jsonparse.py    # 通用 JSON/strict-mode fallback
│   │   │   └── _progress.py     # tqdm interception for real progress bars
│   │   ├── pipeline/            # 编排层(纯逻辑，注入接口)
│   │   │   ├── orchestrator.py  # per-clip 流水线: A/B branching, error isolation
│   │   │   ├── scanner.py       # 扫描+去重: sha256 fingerprint + extension filter
│   │   │   ├── worker.py        # 后台队列+SSE: asyncio.Queue, progress events
│   │   │   ├── subtitle_exporter.py # 字幕导出: iTT/SRT/FCPXML
│   │   │   └── cutplan_service.py # 初剪导演服务: 对话→分镜表生成
│   │   ├── cutplan/             # 初剪导演 Agent(§CutPlan Director)
│   │   │   ├── director.py      # 导演逻辑: scoped tool loop + fallback
│   │   │   ├── prompts.py       # 双语文案 + tool schema (EN/ZH)
│   │   │   ├── format.py        # 分镜表格式化(纯逻辑，Markdown/JSON)
│   │   │   ├── fcpxml.py        # 分镜表 → Final Cut Pro 项目(纯逻辑)
│   │   │   └── request_parse.py # 自然语言参数解析(正则)
│   │   ├── subtitle/            # 字幕导出模块
│   │   └── api/                 # FastAPI 路由层
│   │       ├── app.py           # create_app: 依赖注入真实适配器
│   │       ├── routes_footage.py # footage CRUD + scan trigger
│   │       ├── routes_jobs.py    # job status, pause/resume/retry
│   │       ├── routes_cutplan.py # cut plan CRUD + generation
│   │       ├── routes_subtitles.py # subtitle export endpoints
│   │       ├── routes_settings.py  # settings CRUD + config validation
│   │       └── sse.py           # SSE event broadcasting
│   ├── tests/
│   │   ├── unit/                # 全 mock，无外部依赖 (538+)
│   │   ├── integration/         # @pytest.mark.integration，碰真实依赖
│   │   └── fakes/               # 各 port 的假实现 + 样本素材
├── docs/                        # proposal, detailed-design, architecture, tasks/
│   └── images/example.png       # UI screenshots (README 引用)
├── macos/                       # 原生 SwiftUI App（XcodeGen：project.yml → CutFinder.xcodeproj）
│   ├── project.yml              # Swift 6，macOS 14+，Debug 指向本仓库 backend/
│   └── CutFinder/
│       ├── App/                 # CutFinderApp(菜单/快捷键) · AppState · CutplanModel · DebugHooks(仅 Debug)
│       ├── API/                 # APIClient(唯一与引擎通信处) · Models(Codable DTO)
│       ├── Backend/             # BackendManager(引擎子进程) · Runtime(首次安装/路径/模型服务探测)
│       ├── Theme/               # Theme.swift 设计 token（§12）
│       ├── Views/               # Rail · Library · Detail · Jobs · Cutplan · Subtitles · Logs · Settings · Setup · Common
│       └── Resources/           # Info.plist · entitlements · Assets(AppIcon)
├── branding/                    # Logo, icons (full-logo.png; app-icon-macos.swift 绘制 App 图标)
└── scripts/                     # Helper scripts (e.g. model download, CI helpers)
```


---

## 3. 后端模块详细设计

每个模块给出：**职责 / 接口 / 输入 → 输出 / 依赖 / 如何独立测**。

### 3.1 Config（配置）

- **职责**：提供类型安全的配置对象；区分**密钥/端点**与**用户偏好**两类来源。
- **两类来源**：
  - **密钥/端点 → 全局配置 / OS env vars**（`pydantic-settings` 读取，不入库不进 git）：`OPENAI_BASE_URL`、`OPENAI_API_KEY`。
  - **用户偏好 → JSON**（`<库>/.cutfinder/config.json`）：`source_folders`、`library_path`、`text_model`、`vision_model`、`whisper_model`、`extensions`（默认 `.mov .mp4 .m4v`）、`broll_frame_count`（默认 3）、`vad_threshold`（默认 0.15）。
- **接口**：`resolve_env() -> EnvSettings`（全局配置优先，OS env 覆盖）、`load_config() -> AppConfig`、`save_prefs(Prefs)`。`AppConfig` 合并全局配置/OS env 与 JSON 两部分；全部缺失时给出明确报错（OpenAI 兼容服务端配置必填）。
- **独立测**：用 `monkeypatch` OS env + 临时 JSON，断言合并结果、默认值；全局配置缺失时报错。

### 3.2 MetadataProbe（元数据探测，适配器）

- **接口**（`ports/probe.py`）：
  ```python
  class MetadataProbe(Protocol):
      def probe(self, path: Path) -> VideoMetadata: ...
  ```
  `VideoMetadata`：`capture_time: datetime | None`、`date_source: "embedded"|"file"`、`duration_s`、`width`、`height`、`fps`、`codec`、`has_audio: bool`。
- **真实实现**：`ffprobe -show_format -show_streams -printformat json`，读 `format.tags.creation_time`（QuickTime）。无内嵌时间则回退 `st_birthtime`（macOS），`date_source="file"`。
- **独立测**：单元测试用 fake（返回固定 `VideoMetadata`）。适配器本身用 `@pytest.mark.integration` + 样本 `.mov` 验证真实解析。

### 3.3 ThumbnailMaker / FrameExtractor（缩略图 / 抽帧，适配器）

- **接口**（`ports/media.py`）：
  ```python
  class ThumbnailMaker(Protocol):
      def make(self, path: Path, out_path: Path) -> Path: ...   # 代表帧
  class FrameExtractor(Protocol):
      def extract(self, path: Path, count: int) -> list[Path]: ... # 均匀采样
  ```
- **真实实现**：ffmpeg。缩略图取偏中部一帧；抽帧按时长均匀取 `count` 帧（默认 3）。
- **独立测**：fake 返回事先准备的图片路径；适配器集成测试对样本视频验证产出文件存在、尺寸合理。

### 3.4 SpeechDetector（A/B 判定，适配器）

- **接口**（`ports/speech.py`）：
  ```python
  class SpeechDetector(Protocol):
      def speech_ratio(self, path: Path) -> float: ...  # 0..1
  ```
- **真实实现**：Silero VAD。`speech_ratio >= 阈值(默认 0.15)` → 判 A-roll，否则 B-roll。阈值可配置。
- **独立测**：fake 直接返回设定的比例，验证编排层据此分支；适配器集成测试用一段有解说/一段纯空镜样本。

### 3.5 Transcriber（语音转写，适配器）

- **接口**：
  ```python
  class Transcriber(Protocol):
      def transcribe(self, path: Path) -> Transcript: ...
  ```
  `Transcript`：`full_text: str`、`segments: list[Segment(start_s, end_s, text)]`。
- **真实实现（两种引擎，由 `transcription_engine` 偏好选择，均为本地独立进程、不走 OpenAI 兼容服务端）**：
  - **`mlx-whisper`**（large-v3，中文）—— `adapters/mlx_whisper.py`。
  - **Qwen3-ASR + Qwen3-ForcedAligner**（经 `mlx-audio` 本地运行）—— `adapters/qwen_transcriber.py`：先按 Silero VAD 把音频切成 ≤ `qwen_max_chunk_s`（默认 60，上限 300，受对齐器约 400 秒时间戳范围限制）的片段，逐段用 Qwen3-ASR 出准确中文/中英文本、用 ForcedAligner 出逐字时间戳，偏移回整段时间轴后再归并成字幕 cue。中文更准且时间轴不漂移；OpenAI 兼容服务端无法经 HTTP 托管对齐器，故必须本地跑，模型下载到 `models/qwen/`。该选择作用于所有 A-roll 语音处理（编目转写、关键帧、字幕导出）。
- **转写前人声分离**（见 §3.14）：构造可注入 `VocalSeparator`；注入时先抽干声去 BGM 再转写，分离失败回落原始音频。whisper 路径补防幻觉 kwargs（如 `condition_on_previous_text=False`），Qwen 路径用 `repetition_penalty` + 按片段时长限制 `max_tokens` 防止 ASR 复读。`transcribe()` 端口签名不变——是否分离由构造时是否注入 separator 决定。
- **独立测**：fake 返回固定文本；适配器集成测试用一段短中文语音样本。

### 3.6 Summarizer（A-roll 文本总结，适配器→OpenAI 兼容服务端）

- **接口**（`ports/ai.py`）：
  ```python
  class Summarizer(Protocol):
      def summarize(self, transcript_text: str) -> SummaryResult: ...
  ```
  `SummaryResult`：`summary: str`（中文简介）、`tags: list[str]`。
- **真实实现**：OpenAI 客户端指向本地 OpenAI 兼容服务端（`base_url=OPENAI_BASE_URL`、`api_key=OPENAI_API_KEY`，来自全局配置 / OS env；`model=text_model` 默认 `Qwen4-35B-A3B`）。用**结构化输出**（JSON）约束返回 `{summary, tags}`。
- **独立测**：fake 返回固定 `SummaryResult`；适配器集成测试需本机 OpenAI 兼容服务端（如 OMLX），打 `integration` 标记。

### 3.7 VisionTagger（B-roll 画面识别，适配器→OpenAI 兼容服务端）

- **接口**：
  ```python
  class VisionTagger(Protocol):
      def describe(self, frame_paths: list[Path]) -> VisionResult: ...
  ```
  `VisionResult`：`description: str`（中文画面描述）、`tags: list[str]`。
- **真实实现**：把抽帧读成 **base64**，按 OpenAI 视觉消息格式（`image_url` data URI）发给本地 OpenAI 兼容服务端（同样用全局配置 / OS env 的 `OPENAI_BASE_URL`/`OPENAI_API_KEY`，`model=vision_model` 默认 `Qwen4-35B-A3B`），一次请求带多帧；结构化输出 `{description, tags}`。
- **独立测**：fake 返回固定结果；适配器集成测试需本机 OpenAI 兼容服务端（如 OMLX）。

### 3.8 LibraryWriter（库文件组织，适配器）

- **职责**：把原文件**复制**到 `库/YYYY-MM-DD/A-roll|B-roll/`，保留时间，处理重名，校验。**原文件只读。**
- **接口**（`ports/library.py`）：
  ```python
  class LibraryWriter(Protocol):
      def copy_into(self, src: Path, date: date, roll: RollType) -> Path: ...
  ```
- **真实实现**：`shutil.copy2`（保留 mtime/atime；内嵌拍摄时间天然不变）。目标已存在同名则追加 ` (1)` 等序号，不覆盖。复制后校验大小一致。
- **独立测**：在临时目录用真实小文件即可（不算重依赖），断言：原文件未被改动、目标路径符合 `日期/类型`、重名不覆盖、mtime 保留。

### 3.9 CatalogRepository（数据仓储）

- **职责**：所有 SQLite 读写的唯一入口（见 §5 数据模型）。
- **接口**（节选，`ports/repository.py`）：
  ```python
  class CatalogRepository(Protocol):
      def exists_fingerprint(self, fp: str) -> bool: ...
      def upsert_clip(self, clip: Clip) -> int: ...
      def get_clip(self, clip_id: int) -> Clip | None: ...
      def query_clips(self, f: ClipFilter) -> list[ClipSummary]: ...
      def search(self, q: str) -> list[ClipSummary]: ...       # 转写全文/画面描述
      def set_tags(self, clip_id: int, tags: list[Tag]) -> None: ...
      def correct_roll(self, clip_id: int, roll: RollType) -> None: ...
      def update_analysis(self, clip_id: int, r: AnalysisResult) -> None: ...  # re-analyze
      def create_job(...) / update_job(...) / get_job(...): ...
  ```
- **真实实现**：`sqlite_repo.py`。全文搜索用 SQLite **FTS5** 虚拟表（转写文本 + 画面描述）。
- **独立测**：用 **内存 SQLite**（`:memory:`）跑真实实现的单元测试——快且无外部依赖，验证 CRUD、查询过滤、FTS 搜索、幂等 upsert。

### 3.10 Scanner（扫描去重，纯逻辑）

- **职责**：遍历源文件夹，按扩展名白名单过滤，算**文件指纹**，与仓储比对，产出「待处理新片段」清单。
- **指纹**：`sha256(文件大小字节 + 头部 4MB)`——避免全量读大文件，又能稳定去重。
- **依赖（注入接口）**：文件系统遍历、`CatalogRepository.exists_fingerprint`。
- **独立测**：用临时目录造文件 + 内存仓储，验证：只挑白名单扩展名、跳过已存在指纹、同内容不重复入列。

### 3.11 Pipeline Orchestrator（编排，纯逻辑——隔离的核心）

- **职责**：对单个片段执行流水线，**只依赖接口**，不碰任何真实外部依赖：
  ```
  probe 元数据 → 生成缩略图
    → speech_ratio 判 A/B
       A: transcribe → summarize(OpenAI 兼容·文本)
       B: extract 抽帧 → describe(OpenAI 兼容·视觉)
    → repository.upsert_clip(+tags +transcript/description)
    → library.copy_into(复制到日期/类型目录)
    → 发进度事件
  ```
- **错误处理**：任一步失败 → 该片段 `status=error` 记录错误信息，**整批继续**，可重试；不影响其他片段。
- **幂等**：开始前再查指纹；已 `done` 跳过。
- **重新分析单个片段（re-analyze）**：对已入库片段强制重跑 AI 分析（VAD→A/B、转写+总结 / 抽帧+视觉），用于换模型或结果不理想时刷新。语义：
  - **不重新复制**原文件（`library_path` 不变），**不改**已有元数据/拍摄时间。
  - **保留手动纠正**：`roll_source='manual'` 的 A/B 判定不被自动结果覆盖；`source='manual'` 的标签保留，只刷新 `source='auto'` 的标签与 `summary`/`description`/转写。
  - 走与批量相同的队列与 SSE 进度（单片段任务）。
- **依赖（全部注入）**：`MetadataProbe, ThumbnailMaker, FrameExtractor, SpeechDetector, Transcriber, Summarizer, VisionTagger, LibraryWriter, CatalogRepository`。
- **独立测**：注入**全部假适配器**，断言：
  - A 分支调用了 transcribe+summarize、未调用 vision；B 分支相反；
  - 错误注入时该片段标 error 且循环继续；
  - 已处理片段被幂等跳过；
  - 落库内容与复制目标正确；
  - re-analyze：刷新了 auto 标签/简介，但保留了 manual 标签与 manual 的 A/B，且未调用 LibraryWriter（不重复制）。这是测试金字塔的重点，覆盖业务逻辑且毫秒级。

### 3.12 Worker + Job Queue（后台队列 + SSE）

- **职责**：接收扫描/处理请求 → 入队 → 单 worker **顺序**处理（尊重模型显存，由服务端负责换模型）→ 把每个片段的开始/完成/失败作为**进度事件**通过 SSE 推给客户端（原生 App 目前用轮询 `/jobs`）。
- **实现**：`asyncio.Queue` + 后台 task；进度用 `asyncio` 事件广播给 SSE 连接。Job 状态（total/done/error）持久化到仓储，便于刷新页面后恢复。
- **独立测**：注入假编排器，验证队列顺序、进度事件序列、job 状态推进；SSE 用 FastAPI TestClient 断言事件流。

### 3.13 SubtitleExporter（字幕导出，独立工具——v1 之外）

> 与 per-clip 流水线**完全解耦**：输入是一段**已剪辑完成的成片**（不一定在素材库里），**重新转写**对齐成片自己的时间轴，导出 **iTT（FCP 原生）+ SRT**，**不入库、不分类、不复制源视频**。

- **职责**：成片 → `mlx-whisper` 转写（按成片口语语言）→ 格式化为 iTT/SRT → 写入用户选定的输出文件夹。
- **复用**：`MetadataProbe`（`fps`/`duration`）、`Transcriber`（`Transcript{full_text, segments:[Segment]}`）、Worker 队列 + SSE、`output_language` 配置、`/api/open`。
- **语言**：只转写、不翻译。`output_language` 表示成片本身的口语语言（用户自知）；`Transcriber.transcribe` 增 `language: str | None=None`，把它作为 `mlx_whisper` 的 `language` 提示传入（`zh`→中文、`en`→英文），并写入字幕 `xml:lang`。不引入任何翻译（中文成片导出英文字幕等需求留作将来）。
- **纯逻辑格式化**（`subtitle/format.py`，无 IO）：
  ```python
  def to_srt(segments: list[Segment]) -> str: ...                       # HH:MM:SS,mmm
  def to_itt(segments: list[Segment], *, language: str, fps: float) -> str: ...  # TTML
  ```
- **服务**（`pipeline/subtitle_exporter.py`，注入接口）：
  ```python
  def export(self, video_path: Path, out_dir: Path, formats: list[str], language: str) -> list[Path]:
      # probe(fps) → transcribe(language) → 写 <名>.<lang>.{itt,srt}（同名不覆盖）→ 返回路径
  ```
- **Worker**：新增 job kind `subtitle`，payload `SubtitleRequest{video_path, out_dir, formats, language}`；产出路径放内存结果存储（避免改 DB schema），由 `GET /api/subtitles/{job_id}` 读取。
- **硬约束**：源视频只读（绝不改名/改写）；只在选定文件夹新建字幕文件。
- **去 BGM**（见 §3.14）：成片往往混了 BGM，本工具的 transcriber 恒注入 `VocalSeparator`、强制分离后再转写。
- **进度同步**：`export(..., on_progress)` 透传单一 0..1 进度；transcriber 内部把分离 [0, W] + 转写 [W, 1] 合成（W≈0.4），进度来自拦截 Demucs/mlx-whisper 各自的 tqdm。worker 把 subtitle job 改 `total=100`、节流写 done + SSE，前端渲染真实进度条。
- **iTT 决策**：TTML + `ttp:timeBase="media"` + HH:MM:SS.mmm 时钟码；fps 读取备用。验收须真机导入 Final Cut Pro 验证。
- **独立测**：格式化用黄金串（时码边界/转义/空分段）；服务注入假 probe/transcriber，断言把 `language`（zh/en）透传给 transcribe、按 formats 产出。

### 3.14 VocalSeparator（转写前人声分离，适配器）

> 治理 BGM 污染 transcript：whisper 前抽出人声干声、扔掉伴奏。

- **接口**：
  ```python
  class VocalSeparator(Protocol):
      def isolate(self, path: Path) -> np.ndarray: ...   # whisper 就绪的 16k 单声道 float32
  ```
- **真实实现**：`DemucsSeparator`（`adapters/demucs_separator.py`）——
  1. ffmpeg 抽 **44.1kHz 立体声 f32**（Demucs 原生采样率，不能用 16k）；
  2. `demucs.api.Separator("htdemucs", device=<mps|cpu>)` 分离，取 `separated["vocals"]`；
  3. 下混单声道 + 重采样 **16kHz** → `np.float32`（与 whisper 输入一致，drop-in）。
- **接线**：构造一个共享 `DemucsSeparator`；字幕导出 transcriber 恒注入（强制），A-roll orchestrator transcriber 仅当 `vocal_separation=true` 才注入（默认关）。
- **依赖**：`demucs`；模型懒加载缓存到实例，device 自动选 MPS 回落 CPU。
- **独立测**：单测用假 separator（断言其输出进 whisper、抛异常时回落）；`DemucsSeparator` 走集成测试（真模型，含 BGM 样本）。

### 3.15 CutDirector（初剪导演 Agent，独立工具——v1 之外）

> 在已编目素材库之上，通过多轮对话，依据用户给的日期范围 / 目标时长 / 风格 / 节奏 / 画面比例，产出一份精确到片段内 in/out 的文字分镜表（A-roll 叙事主线 + B-roll 插空），供用户照搬到剪辑软件，或发送到 Final Cut Pro（见下文 FCPXML 导出）。不渲染视频。

- **架构**：把"会算错、要稳定"的部分交给确定性代码；把"需要创意"的部分交给 LLM 工具调用环。LLM 跑飞时由确定性脚手架 + 护栏兜底。
- **复用**：`CatalogRepository`（检索编目 + transcript segments + 关键帧）、`VisionTagger`+`FrameExtractor`（现场看 B-roll）、现有 OpenAI 兼容文本 client。
- **工具集**（`ports/cutplan.py`，LLM 只能调这些）：
  ```python
  class FootageRetriever(Protocol):
      def search_footage(self, date_from, date_to, roll=None, tags=None, query=None) -> list[ClipBrief]: ...
      def get_clip_detail(self, clip_id: int) -> ClipDetail: ...   # transcript segments + 关键帧
  class BrollInspector(Protocol):
      def inspect_broll(self, clip_id: int) -> VisionResult: ...   # 现场抽帧调 Qwen4
  class LLMAgentClient(Protocol):
      def run_tools(self, messages, tools) -> AgentStep: ...        # tool_calls 或 final content
      def complete(self, messages) -> str: ...                       # 纯补全（staged 模式）
      def count_tokens(self, messages) -> int | None: ...           # token 计数（按真实分词器）
  ```
- **in/out 时间码来源**：**A-roll 主线** in/out = 所选 transcript segment 的边界（让 LLM 按 segment 序号选段，映射回 `start_s/end_s`）；**B-roll 插空**优先用已有关键帧切点，没有则取默认窗口，必要时 `inspect_broll` 抽帧确认。
- **护栏**：最大工具轮数 `cut_max_tool_rounds`（默认 0 = 不限；不限时连续几轮没有新内容就催促收口，仍不收口则回落）；时长校验 `sum(out_s-in_s)` ∈ `[target_min_s, target_max_s]`，超/欠回灌一轮；视觉调用预算 `cut_vision_budget`（默认 0 = 不限）。时长累计与区间校验全走代码。
- **纯逻辑格式化**（`cutplan/format.py`，无 IO）：按章节（=拍摄日期）分组输出 Markdown 分镜表。
- **B-roll 盖口播 / 单独成段**（`cutplan/cover.py`，纯函数）：模型对每个 B-roll 给 `placement`（`cover`/`standalone`）和 `cover_at_s`（A-roll 片段内时间）；分镜表里 cover 紧跟它起始所在的 A-roll 镜头。Python 强制：连续的同日 A-roll 为一段，首个 cover 前先露出说话人 2 秒；cover 互不重叠、不跨日期、可跨段内接缝；放不下时依次后移/截短、前移（下限 2 秒，原本更短则按原长），仍放不下就改为紧接该段之后的单独镜头（不静默丢素材）。cover 不计总时长。双机位：覆盖时刻 B 正在录制时按内嵌 `capture_time`（录制开始时刻，整秒精度，不校正相机钟差）对齐 B 的 in 点。旧方案缺省 `standalone`。
- **FCPXML 导出**（`cutplan/fcpxml.py`，纯函数：CutPlan + ffprobe 数据 → FCPXML 1.11）：仅硬切，`standalone` 镜头按分镜表顺序放在主故事情节，`cover` 镜头是所属 A-roll 片段的连接片段（`lane="1"`、音量 -96dB 静音（FCP 13 导入时会丢掉 `srcEnable="video"`，不能靠它），offset 用父片段的源时间；spine 与连接片段的 offset、所有 duration 都对齐**序列**帧格，即使父片段帧率不同；clip 的 start 与章节标记对齐该片段自身帧格。此规则经 Final Cut Pro 导入验证），每章首镜头打章节标记；项目名 = 会话标题 + 生成时间。时间全部用有理数并对齐整帧、限制在素材时长内；起始时间码按时间码轨自身帧率换算（含丢帧；DJI 50p 素材按 25 fps 计时间码）。序列分辨率/帧率取占镜头时长最多的格式，其他帧率的镜头抽帧适配而不变速。照片按静帧处理。任一素材缺失即整体报错并列出文件名；源文件只读。
- **编排**：`handle_message(session_id, user_text)` 跑工具调用环 + 护栏，产 `CutPlan`；refine 轮把既有 plan + 对话历史作为上下文重跑相关步骤。
- **会话持久化**：新表 `cut_sessions`/`cut_messages`/`cut_plans`/`cut_events`（见 §5），可重开、可删除。
- **Worker**：新增 job kind `cutplan`，经 SSE 推工具活动 + 助手 token + plan ready 事件。
- **硬约束**：全程只读编目与副本，不碰源文件、不渲染、不联网；素材须先入库。
- **首要风险**：本地模型 function-calling 不收敛（Qwen3.6 上实测）——已退化为「分阶段受限调用」并设为默认：检索由 Director 用代码完成，再把紧凑素材清单交给模型结构化补全分镜表 JSON。
- **按天 mini-agent**：每个拍摄日期跑一个 scoped 工具调用环——只给 `get_clip_detail`/`inspect_broll`/`emit_plan`，不给 `search_footage`（当天素材已确定性检索好喂进上下文）。开关 `cut_director_mode`（agent/staged，默认 agent）；含每日去重护栏 + round-cap 半程催收。
- **失败日期与输出上限**：每次回复上限为 `cut_max_output_tokens`（默认 65536，等待时间随之放宽）；`finish_reason=length` 按“被截断”报告而非空回复。某天生成失败时记入 `CutPlan.failed_days`（日期 + 简短原因），App 对话、Markdown 和已保存方案里标为“生成失败”，FCPXML 只导出成功的日期；再次生成该日期成功即移除标记。工具环回退原因写入日志和进度。单日内容超过一次回复上限时不分批。
- **实时进度与生成过程**：Director 每一步都发一个 `CutEvent`（kind：step / day_start / day_done / day_failed / fallback / review / critic_issue / critic_done / note_replaced 等，带日期和数据），写进 `cut_events`，按轮次（第几条用户消息）归组；内存里的 progress 串只做实时那一行。`GET /api/cut/sessions/{id}?events_after=<id>` 只取新事件，App 轮询增量读取，所以快步骤不会漏、切换对话或重启后过程还在。已完成日期的部分 plan 照旧先渲染。
- **导演笔记（按天）**：每天的 `note`（怎么剪的）和可选 `todo`（需要用户处理的事：缺镜头、没用上的素材、要确认的地方）存进 `CutPlan.day_notes`，每天只留当前版本——审片或 refine 重做某天就替换那天的笔记，旧笔记作为 `note_replaced` 事件留在生成过程里。`CutPlan.note` 不再拼接每天的笔记（旧方案仍保留它，App 照常显示）。
- **refine 按日期合并**：以旧 plan 为基底建 `merged`，本轮只重做范围内日期——成功覆盖该天、失败保留旧那天。
- **审片 critic agent**（默认开 `cut_critic_enabled`）：全片拼好后跑一次 critic LLM 调用，只评主观质量（节奏松紧/叙事连贯/A-roll 主线与 B-roll 空镜配比），输出结构化修订意见。
- **综艺特效**（默认开 `cut_effects_enabled`，`EffectsService`）：每轮结束、状态转 idle 之前执行；失败只记进生成过程，不影响分镜表。
  - **不存进 `CutPlan`**（plan 每轮重建）：存 `cut_effects` 表，锚定 `clip_id` + 源时间。每次按当前分镜表重新定位，放不下的暂不导出、镜头恢复后再回来；`seen` 记录看过的台词，只有新台词才问模型。
  - **选点**：文本模型按台词挑（B-roll 用画面描述），优先用特效库；库里没有才在某个内置模板上新建外观（贴纸字、颜色、缩放），先入库再渲染。视觉模型再看每处一帧，可换可弃。
  - **摆放规则全走代码**（`effects/placement.py`）：必须整段落在一个主线镜头内、不被 cover 盖住，两处间隔 ≥ 4 秒，任意一分钟 ≤ 4 处，同一特效 40 秒内不重复。
  - **渲染**：叠加层 ProRes 4444（lane 2，在 cover 之上）；缩放和震屏是镜头自身的 `adjust-transform` 关键帧；定格是不透明叠加层，不改时间线长度，原声继续。缺人脸/人物，或 HDR 素材上需要复制画面的特效，退回「推镜+花字」。
  - **分层**（`Template.parts`、`Template.layers`）：18 个特效由几样东西组成，一次分析、同时写成几个视频 `<key>-<层>.mov`（花字总在最上面），`applied.json` 记 `layers`；备注 `CutFinder 特效 <key>-<层>`，`Timeline.effects` 把同一片段上时间重叠的同 key 视频读成一个特效，共用音效和推镜。叠起来和一个视频时一样。整体的（紫色思考云）、只有一样东西的、只有花字的（推镜、震屏）仍是一个 `<key>.mov`。剪口压到任一层，整组去掉，包括用户挪开的层。
  - **叠加**（`Instruction.also`、`_put`、`_clash`）：只有对话里点名的特效能叠在已有特效上，或几个一起叠在同一处，新的在更高的 lane。给的是一段时间就先找空位，没有再叠。不能叠：同一个特效、`Template.alone`（带关键帧，或重画人物的：推镜、震屏、大头等）、两行花字；做不到的那个单独说明，其余照加。没点名的加特效和粗剪仍不重叠。
  - **单件**（`Template.of`、`_SINGLES`）：4 个组合（闪亮大眼、头顶乌云、大脑启动中、雷劈炸毛）里的 9 样东西也是特效库里的内置特效（`sparkle-eyes-stars` 等），画法、随机种子和组合里那一层相同，只留那一层，不带花字。只有用户点名才用：粗剪、没点名的加特效、发图匹配都不会选；关掉的单件点名也不加，助手会说明。
  - **内置特效共 28 个**，贴纸和背景全部由代码绘制。无语六个点是本人的头缩成六个浅蓝描边的小贴纸，左右各三个依次弹出，排位时避开其他人的脸；无语大汗滴在额角挂一滴汗再慢慢滑下，画面缓缓推近；两者都不改动五官。气到冒火、鼻涕泡靠 `cover_vision marks` 的眼睛和鼻子位置定位；气到冒火由代码模拟火焰（`effect_fire.py`），烧在头发上方、不遮脸，头顶没空间时改从两耳喷出；水壶、乌云要求头顶有空间；漩涡天空只画背景、人物处留空，所以 HDR 素材也能用；“花字”（`caption-pop`）只有一行字，默认在下方，挡脸就依次试更低、上方、缩小，都不行就不做；用户可指定颜色（`EffectTweak.colour`）；超大字只接受 1–4 个字（英文 1–4 个词），超出则退回「推镜+花字」。瀑布泪（v2）从量出来的下眼睑下沿开始流，跟着歪头转，眼睛完整露出；闪亮大眼是把本人的眼睛抠出来放大成带白边的贴纸，不改动五官。脑内小剧场要另一段画面：在台词里找 B-roll 的标签，用命中最多的那段；没有相关素材就退回「推镜+花字」。
    - 云由 `adapters/effect_clouds.py` 画：一团带噪声的球算出高度图，再从上方打光。乌云（v2）在头顶空间不够时缩小、下压，并避开旁边的脸；紫色思考云（v2）像帽子一样罩在一个人的头顶和两侧，大小按头算、跟着歪头，人物在云前面；云、黄蓝弧线和花字短词一起转，字只在眉毛以上绕行且不出画，头顶出画的近景不用它。
    - 魔性字喷涌只接受 1–4 个字的拟声词；大脑启动中把花字当大标题；哈哈哈飞头复制画面里的头，所以不支持 HDR。
  - **特效库**：`effects/index.json` + `library/builtin/`（定义在 `effects/catalog.py`，每次加载刷新）+ `library/custom/`（只增不改）。内置特效不带预览，首次使用时在本机生成，所以仓库和 App 包里没有任何人的画面。
  - **特效库页面**（⌘7，`Views/Effects/EffectsView.swift` → `api/effect_routes.py`）：浏览内置和自定义特效，看使用场景、限制和预览，单独开关，在 Finder 中打开文件夹；不能编辑或删除。
  - **音效库**（⌘8，`Views/Sounds/SoundsView.swift` → `api/sound_routes.py` → `pipeline/sound_service.py`）：用户自己的音效，存在 `~/Library/Application Support/CutFinder/sounds/library/<编号>/`（`sound.json`、`sound.wav`，带画面的还有 `picture.mov`、`poster.jpg`）。仓库和 App 包里没有任何声音。文件是复制进来的，编号固定，用进项目后只能关掉、不能删。
    - 类型：`sound` 只有声音；`card` 是插在两段之间的字卡；`reaction` 是盖住原画面的反应画面。
    - 入库（`adapters/sound_cutter.py`）：裁首尾静音，按最响的 0.4 秒量响度并记下 `gain_db`（不改文件本身），裁掉画面自带的黑边，用波形互相关查重。
    - 合集：画面在一个声音里是静止的，所以每段只认一帧字；字一变就在最近的停顿处切开。画面上没有名字就按停顿切。切出来的先放在 `incoming/`，用户试听、改名、勾选后才入库。
    - 开关存 `effects/disabled.json`，不写进会被刷新的 `effect.json` / `index.json`，所以 App 更新后仍然有效。
    - 关掉的特效不给模型看，也不作兜底（包括「推镜+花字」）或新特效的模板；已有粗剪里的保留记录，但不摆放、不导出，重新打开就恢复。
    - 缺预览时可以按需制作：`EffectsService.make_preview` 从当前素材库均匀挑最多 12 条视频（先 A-roll）依次试，用同一个渲染器出图；都不满足限制就返回原因。
  - **产物**：`<library>/<date>/effects/<clip>/{applied.json,overlays,previews}`，按内容哈希复用。模板 `version` 升级后，旧样子的渲染会在下一轮对话或导出时重画，画不了就保留旧的。没有对话再用的会清理；导出过的（`exported_at`）保留，因为 FCP 工程按路径链接它们。
  - **音效**只按路径引用 Final Cut Pro 自带文件，缺失就跳过并在发送后提示。
- **剪辑助手**（在 Final Cut Pro 项目上直接改特效和剪辑；FCP 项目是唯一依据，不看分镜表）：
  - **读资源库**（`adapters/fcp_library.py`，需要 Final Cut Pro 13）：资源库在 FCP 里打开时 `fcptool` 拒绝读写，所以先把数据库（SQLite 在线备份，只读打开）复制到临时目录，`Original Media` 用符号链接指回原文件，再对副本运行 `fcptool xml export`。原资源库不会被写。`POST /api/fcp/projects` 列出事件和项目。
  - **读时间线**（`cutplan/fcp_timeline.py`，纯函数）：把导出的 FCPXML 变成主故事情节上的片段（时间线位置 ↔ 文件里的秒数，已减去起始时间码）。能加特效的只有看得见、按原速播放的普通视频片段；复合片段/多机位/同步片段/试演、变速、静帧、空隙、转场、被连接片段盖住的部分都排除，并给出原因。CutFinder 的特效按备注 `CutFinder 特效 <key>` 或叠加文件路径 `/effects/<片段>/overlays/<key>.mov` 识别，音效按备注或“同一片段 + 时间落在特效内 + FCP 自带音效 + 该模板会用的文件名”识别，推镜按 `applied.json` 里的时间和缩放值识别；用户改过的推镜算用户的。
  - **改特效**（`cutplan/fcp_edit.py`，纯函数）：只在导出的 XML 里加或删属于特效的元素（叠加层、音效、推镜关键帧），其余原样保留；叠加层放在同时段所有连接片段之上，音效放在之下。写入方式与粗剪导出共用 `fcpxml.py` 的 `connect_effect`/`add_zoom`，两边都写备注 `CutFinder 特效 <key>`。发回时只带这个项目和它用到的资源、去掉 `uid`，用新名字 `原名 · 助手 v2`（英文 `Assist`），所以原项目不会被替换。
  - **发回 FCP**（`FcpTool.send`）：先试 `fcptool xml import --into`（资源库没打开时）；报“permissions error”说明库在 FCP 里开着，就用 `open -g` 把 FCPXML 交给 FCP，`import-options` 写明资源库，不弹选择框、不抢到前台。随后再导出一次，确认新项目已在库里，并逐个比对层级、位置、时长和入点（超过半帧就算移位），少了或移了位的内容在回复里列出。
  - **粗剪直接进 FCP**（`pipeline/cut_export.py`）：对话可绑定资源库/事件（`cut_targets` 表，`PUT /api/cut/sessions/{id}/target`）；绑定后每次生成完自动发送，也可 `POST /api/cut/sessions/{id}/send` 手动再发，并把新项目记成当前项目。
  - **执行指令**（`pipeline/assist_service.py`）：对话绑定了项目后，消息交给助手而不是导演（“重新生成粗剪…”仍走导演）。时间先用规则解析（`cutplan/assist_parse.py`），操作、点名的特效、花字由文本模型转成 JSON；再从时间线算出素材位置，取台词 + 抽帧，由视觉模型排出 3–4 个方案，依次渲染到成功为止，都不行就用不挑画面的特效兜底。点名的特效做不出来时直接说明，不换成别的。默认一段只加一个。用户调过色的片段不用复制画面的特效，缩放/移动/裁剪过的片段不用跟踪人脸的特效，也不加推镜。
  - **剪辑**：模型只把话读成“删/剪短/切/挪 + 时间或第几段”（`CutRequest`），位置由 `cutplan/cut_requests.py` 算，离已有剪口不到 0.25 秒就对齐到剪口，避免留碎片。先在副本上试剪一次，得出新时长和连带影响，再配上台词和“剪在半句话中间”的提醒，以 `assist_cuts` 提问的形式存进会话（`PendingClarification.edits`），App 显示成清单卡片。用户点“应用”后重新读取项目；项目在这期间改过就重列一遍再问。`POST /api/cut/sessions/{id}/cuts/{n}/preview` 用素材拼出剪口前后各 2 秒。
  - **改已有特效**（`_adjust`、`drop_layers`、`redraw_effect`）：模型看到每个特效在时间线上还有哪些层（`Template.parts`，加上花字），返回去掉哪些、是否放到人后面、新花字，以及装不下的要求。只要有一项做不到就整条不做：说明原因、列出能改的（`assist_change`），不生成新版本。去掉某部分就是删掉那一层，不重画；改字、放到人后面用同一素材时刻、同一随机种子重画，只换各层的引用和备注里的 key，时间、层级、音效、推镜和用户对各层的手动调整不变，用户删掉的层不会回来。`EffectTweak` 随 `applied.json` 保存，剪辑后重加也沿用（含少了哪些层）。拆层之前做的单层特效不能只改一部分，直接说明。选中的“新”特效和原来是同一个时，也按修改处理，不会自己换自己。
  - **用户的音效**（`pipeline/assist_sounds.py`、`Timeline.sounds`、`add_sound`）：第一步读出 `op="sound"`（模型看得到音效库的名字；漏读时由 `SoundHand.is_meant` 按名字或上一步兜底），第二步 `AssistModel.sounds` 读成加/换/删/调（`SoundRequest`），没点名的由 `pick_sound` 按前后 4 秒的台词从库里选。放在画面下方的 `effects` 角色，备注 `CutFinder 音效 <编号>`，音量是 `gain_db` 加上用户要的增减。只在用户要求时才加，粗剪不用。剪口压到的音效整个去掉（`Outcome.sounds`），再和特效一起问要不要重加。
    - **反应画面**（`picture_clip`、`add_reaction`）：点名就带画面，连接在最上层，`adjust-conform type="fill"` 铺满，用自己的声音，原片的声音不停；“只要声音”只放 `sound.wav`。没点名的“合适的音效”永远不带画面。
    - **字卡**（`fcp_cut.Insert`、`TimelineEdit op="insert"`）：插进主故事情节，走剪辑的确认清单（`Cards` → `_propose`）。落在离所说时间最近的剪口，或“第 N 段前面/后面”；说“就在这里切开”才切开原片段。后面的内容往后移，音乐在素材够长时接着放。清单还没确认时说的话都算在改这张字卡；换、去掉字卡也走清单。
  - **给特效换声音**（`pipeline/effect_sounds.py`、`EffectLibrary.sounds`、`PUT /api/effects/{id}/sound`）：`effects/sounds.json` 记“特效 → 用户音效的编号”。由规则读，不靠模型；“以后…”在记忆之前先判断，不会被存成习惯，没绑定项目也能改。导出时（`EffectsService.effect_clip`）用它代替模版的全部音效：放在原来最响那个的时间点，超过特效长度就在结尾 0.2 秒淡出（`connect_sounds`）；音效被关掉或删掉就用回自带的。备注仍是 `CutFinder 特效 <key>`，所以照样算这个特效的声音。已有的项目只在用户回答“都换”或说了时间时才改（`set_effect_sounds`，只动声音）。
  - **剪时间线**（`cutplan/fcp_cut.py`，纯函数）：直接改原 XML，剪口都落在整帧上。连接的字幕、标题、画面跟着原来的片段走，被剪到就变短或去掉；音乐从原来的起点连续播放，早一点结束；碰到剪口的 CutFinder 特效整组去掉，之后再问要不要重加（`assist_readd`）；没有余量的转场去掉。试演、变速曲线、被剪口穿过的次级故事情节直接拒绝，不改动。
  - **“换一个”**：去掉上次加的，在同一段再选，已试过的不再用（`AssistEdit.rejected`）。每次修改记在 `cut_edits` 表。
  - **版本**：默认在助手最新的版本上改；若别的版本在那之后又被改过，先问用哪个（`FcpTarget.known` 记录上次看到的修改时间）。
  - **记忆**（`adapters/assistant_memory.py`、`cutplan/habits.py`）：用户明说“记住…”或“以后…”才存，由规则识别，不靠模型猜；存在 `~/Library/Application Support/CutFinder/assistant-memory.json`，所有素材库共用。加特效和粗剪的提示词都带上这些内容；点名说不喜欢的特效由代码直接排除（这次点名要用的除外）；粗剪的时长、类型、画面比例、顺序会作默认值，不再反问。`/api/assist/memory` 可列出、添加、修改、删除，对应 App 里的“记忆”窗口。
  - **发图**（`LLMAssistModel.match`、`effects/catalog.py` 的 `LOOKS`）：消息最多带 4 张图，存成 JPEG 放在 `<library>/.cutfinder/chat-pictures/<对话>/`，随对话一起删除。本地视觉模型对照每个特效的画面描述，选出最接近的一个再加；没有接近的就直接说没有，不改项目。静态图看不出动作，所以震屏、推镜这类特效要用文字说。
  - **没入库的素材**（`adapters/footage_lines.py`）：先按路径、再按指纹查素材库；查不到就只截取用到的几秒转写，结果只在内存里缓存，不入库、不复制。
- **多片段日 tool 收口修复**：agent 用精简版上下文（每片段一行 + `[有台词]`），staged 仍用完整版；回落时带入已勘察 B-roll 画面描述。
- **逐次生成参数**：`cut_director_mode`、`cut_max_tool_rounds`、`cut_critic_enabled`、`cut_vision_budget` 从全局设置页移到剪辑助手页面「助手设置」弹窗。
- **token 上限**：输入默认不限：`cut_lean_token_budget`（agent）/ `cut_staged_token_budget`（staged 及 agent 的回落路径）为 0，设了值才按真实 token 截断；片段摘要、标签、台词和审片摘要不再截短，助手把所选时间段的每一句台词和画面都交给模型。没保存过新设置的旧默认 200000 按 0 读。输出：剪辑助手的所有调用（理解指令、选特效、看图、看 B-roll 画面、粗剪、审片）都发 `max_tokens = cut_max_output_tokens`（默认 65536，含思考），等待时间按每秒 30 token 随之放宽。一定要发这个字段：不发时 OMLX 用自己的默认值（32768）。输入上限只剩模型的上下文长度，超出时服务端返回 400。
- **开剪前一次问齐**：素材日期、目标时长、视频类型缺哪个就在一张卡片里一起问（`PendingClarification(kind="preflight", fields=[...])`）；口播/其他还带「镜头顺序」项（口播预选按话题、其他预选按拍摄时间，类型未定时由 App 在选了对应类型后显示）。时长可点按钮或自由填写（如「90 秒」），「其他」需填描述。卡片答案以普通消息文本发回，先用正则解析（`request_parse.py`），「上周末」「两分钟」等由本地模型理解（`interpret.py`），日期与数值由代码校验。原始请求与卡片答案一起（`brief`）交给导演。
- **视频类型**：请求字段 `video_type`（`vlog` / `talking` / `other`）、`type_description`、`order`（`strict` / `topic`），存于 `request_json`，无库表变更。导演 prompt 内置 = 通用部分 + 类型部分（`prompts.py`，中英文），不可编辑；旧版保存的 `cut_director_prompt` 被忽略但保留在配置文件中。`talking` 只取 A-roll、按话题分章、默认不加 B-roll；`vlog` 恒为拍摄时间顺序；重排只在单天内（按天生成）。critic 按类型使用不同审片标准。
- **双语支持**：`ui_language`（默认 `en`）控制界面语言与初剪文案；导演/critic prompt 按 `_ZH`/`_EN` 两版切换。
- **独立测**：格式化用黄金串（章节/缩略图引用/时长尾注）；Director 注入假 LLMAgentClient + 假工具，断言 A/B 选段、时长护栏回灌、按天 agent 收口 + 回落、refine 合并。分镜质量不可自动化验收——靠真机抽查。

---

## 4. 外部依赖与 Mock 策略（独立测试的关键）

| 接口(Port) | 真实适配器 | 单元测试替身 | 集成测试(可选, `@pytest.mark.integration`) |
|---|---|---|---|
| MetadataProbe | ffprobe | 返回固定 `VideoMetadata` | 对样本 `.mov` 真解析 |
| ThumbnailMaker/FrameExtractor | ffmpeg | 返回预置图片路径 | 对样本视频真抽帧 |
| SpeechDetector | Silero VAD | 返回设定 `speech_ratio` | 有声/无声样本各一 |
| Transcriber | mlx-whisper / Qwen3-ASR+ForcedAligner | 返回固定 `Transcript` | 短中文语音样本 |
| VocalSeparator | Demucs (`htdemucs`) | 返回固定干声数组 | 含 BGM 样本，验证去伴奏 |
| Summarizer | OpenAI 兼容·文本 | 返回固定 `SummaryResult` | 需本机 OpenAI 兼容服务端 |
| VisionTagger | OpenAI 兼容·视觉 | 返回固定 `VisionResult` | 需本机 OpenAI 兼容服务端 |
| LibraryWriter | shutil 复制 | 真跑(轻，临时目录) | — |
| CatalogRepository | SQLite | 内存 SQLite 真跑 | — |

**原则**：单元测试默认 `pytest`（不带标记）全程不碰真实模型/视频/网络，CI 可跑、秒级完成；集成测试打 `integration` 标记，`pytest -m integration` 在本机手动跑。

---

## 5. 数据模型（SQLite）

```sql
-- 片段主表
CREATE TABLE clips (
  id            INTEGER PRIMARY KEY,
  fingerprint   TEXT UNIQUE NOT NULL,       -- 去重键
  source_path   TEXT NOT NULL,              -- 原文件(只读)
  library_path  TEXT,                       -- 复制后的库内路径
  roll_type     TEXT NOT NULL,              -- 'A' | 'B'
  roll_source   TEXT NOT NULL,              -- 'auto' | 'manual'
  capture_time  TEXT,                       -- ISO; 拍摄时间
  date_source   TEXT NOT NULL,              -- 'embedded' | 'file'
  duration_s    REAL, width INTEGER, height INTEGER, fps REAL, codec TEXT,
  thumbnail_path TEXT,
  summary       TEXT,                       -- A-roll 中文简介
  description   TEXT,                       -- B-roll 画面描述
  status        TEXT NOT NULL,              -- 'pending'|'processing'|'done'|'error'
  error         TEXT,
  created_at    TEXT, processed_at TEXT
);

CREATE TABLE tags (
  id INTEGER PRIMARY KEY,
  clip_id INTEGER NOT NULL REFERENCES clips(id) ON DELETE CASCADE,
  name TEXT NOT NULL,
  source TEXT NOT NULL,                      -- 'auto' | 'manual'
  UNIQUE(clip_id, name)
);

CREATE TABLE transcripts (
  clip_id INTEGER PRIMARY KEY REFERENCES clips(id) ON DELETE CASCADE,
  full_text TEXT,
  segments_json TEXT                         -- [{start_s,end_s,text}]
);

CREATE TABLE jobs (
  id INTEGER PRIMARY KEY,
  status TEXT NOT NULL,                      -- 'running'|'done'|'failed'
  total INTEGER, done INTEGER, failed INTEGER,
  started_at TEXT, finished_at TEXT
);

-- 全文搜索(转写 + 画面描述)
CREATE VIRTUAL TABLE clips_fts USING fts5(
  summary, description, transcript, content=''
);

-- 初剪导演 Agent 会话
CREATE TABLE cut_sessions (
  id INTEGER PRIMARY KEY,
  title TEXT,
  request_json TEXT,                  -- 最近一次 RoughCutRequest
  status TEXT NOT NULL,               -- 'idle'|'running'|'error'
  created_at TEXT, updated_at TEXT
);

CREATE TABLE cut_messages (
  id INTEGER PRIMARY KEY,
  session_id INTEGER NOT NULL REFERENCES cut_sessions(id) ON DELETE CASCADE,
  role TEXT NOT NULL,                 -- 'user'|'assistant'|'tool'
  content TEXT,
  tool_json TEXT,                     -- 可选: tool_calls / tool_result 原文
  created_at TEXT
);

CREATE TABLE cut_plans (
  id INTEGER PRIMARY KEY,
  session_id INTEGER NOT NULL REFERENCES cut_sessions(id) ON DELETE CASCADE,
  plan_json TEXT NOT NULL,            -- CutPlan{shots[], total_s, target_*, chapters[], day_notes[]}
  created_at TEXT
);

CREATE TABLE cut_events (             -- 生成过程，每步一行
  id INTEGER PRIMARY KEY,
  session_id INTEGER NOT NULL REFERENCES cut_sessions(id) ON DELETE CASCADE,
  turn INTEGER NOT NULL,              -- 第几条用户消息开启的这一轮
  kind TEXT NOT NULL,
  day TEXT,
  text TEXT,
  data_json TEXT,
  created_at TEXT NOT NULL
);
```

**表说明：**

| 表 | 用途 |
|---|---|
| `clips` | 片段主表，每文件一条记录（指纹去重），含元数据/A-B-roll判定/缩略图路径 |
| `tags` | 片段标签，自动或手动来源，级联删除 |
| `transcripts` | A-roll 转写全文 + segment 数组，与 clips 1:1 级联删除 |
| `jobs` | 扫描/分析任务状态（total/done/error），刷新页可恢复进度 |
| `clips_fts` | FTS5 全文搜索虚拟表，索引 summary + description + transcript |
| `cut_sessions` / `cut_messages` / `cut_plans` / `cut_events` | 初剪 Agent 会话、消息历史、分镜表与生成过程，级联删除 |

**位置：** `<库>/.cutfinder/catalog.sqlite`，缩略图在 `<库>/.cutfinder/thumbnails/`。

---

## 6. API 设计（REST + SSE）

| 方法 | 路径 | 说明 |
|---|---|---|
| POST | `/api/scan` | 触发扫描+处理；body 可选覆盖源文件夹；返回 `job_id` |
| GET | `/api/jobs/{id}` | 查 job 状态(total/done/failed) |
| GET | `/api/jobs/{id}/events` | **SSE** 进度流(每片段 start/done/error) |
| GET | `/api/clips` | 列表；query：`date`、`type=A|B`、`tag`、`q` |
| GET | `/api/clips/{id}` | 详情(简介/描述/标签/转写/元数据/路径) |
| PATCH | `/api/clips/{id}` | 纠正 `roll_type`、编辑 `summary` |
| PUT | `/api/clips/{id}/tags` | 整体替换标签(手动增删) |
| POST | `/api/clips/{id}/reanalyze` | 重新分析单个片段(重跑 AI；保留手动纠正/标签，不重复制)；返回 `job_id` |
| GET | `/api/search?q=` | 跨简介/描述/转写全文搜索(FTS5) |
| GET | `/api/clips/{id}/thumbnail` | 缩略图图片 |
| GET / PUT | `/api/settings` | 读/写配置（统一 `prefs` 视图：库级 prefs + machine-global 键合并，密钥 mask） |
| POST | `/api/subtitles/export` | 字幕导出(body `{video_path, out_dir, formats?, language?}`)；返回 `job_id` |
| GET | `/api/subtitles/{job_id}` | 取该导出 job 的产出文件路径(完成后) |
| POST | `/api/pick-file` | 原生选文件(macOS `choose file`)；对齐已有 `/api/pick-folder` |
| POST | `/api/cut/sessions` | 初剪 Agent：新建会话(可选 title)→ session |
| GET | `/api/cut/sessions` | 会话列表(id/title/updated_at) |
| GET | `/api/cut/sessions/{id}` | 会话详情(消息历史 + 最近 plan) |
| DELETE | `/api/cut/sessions/{id}` | **删除对话**(级联清消息与 plan) |
| POST | `/api/cut/sessions/{id}/messages` | 发用户消息；body `{text, request?}`→ 入队 `cutplan` job |
| GET | `/api/cut/sessions/{id}/plan` | 最近 plan(含 markdown 分镜表渲染) |
| PUT | `/api/cut/sessions/{id}/target` | 选择对话使用的 Final Cut Pro 资源库、事件和项目 |
| POST | `/api/cut/sessions/{id}/send` | 把最近 plan 作为新项目送进所选资源库（缺素材返回 409 并列出文件） |
| POST | `/api/fcp/projects` | 列出资源库里的事件和项目 |

- API 层**薄**：只做参数校验(pydantic)、调用编排/仓储、序列化。
- 纠正 `roll_type` 写入 `roll_source='manual'`，重扫不被自动判定覆盖（"记住纠正"）。

---

## 7. 原生界面模块设计（SwiftUI）

视觉规范见 §12，App 外壳与引擎托管见 §11。所有界面只通过 `APIClient` 与引擎通信；跨页面的长任务状态放在 `@Observable` 模型上，切换页面不中断：

| 模块 | 职责 |
|---|---|
| `API/APIClient` + `Models` | 唯一 HTTP 封装（async/await），FastAPI `detail` 错误转成中文提示；DTO 宽容解码 |
| `App/AppState` | 当前页、素材列表、客户端筛选/排序/按本地拍摄日分组、任务轮询（2s，完成后刷新素材与详情）、toast |
| `Views/Rail` | 左侧图标栏：五个页面（⌘1–⌘5）、任务活动点、引擎状态灯、设置入口 |
| `Views/Library` | 筛选栏（类型/月份日期/标签）、搜索、日期分组缩略图墙（缩略图直接读磁盘）、扫描进度条 |
| `Views/Detail` | 右侧详情面板：预览、拍摄时间（回退文件时间时提示）、改 A/B、标签增删、剪辑点建议、转写、文件信息、重新分析 |
| `Views/Jobs` · `Views/Logs` | 任务队列（暂停/恢复/重试/删除）；后端日志实时尾随与级别过滤 |
| `Views/Cutplan` + `App/CutplanModel` (§3.15) | 对话列表 / 与助手对话（每轮的生成过程、澄清选项）/ 对话里的导演笔记（需要你处理、按天笔记、拷贝 Markdown）/ 右侧 Final Cut Pro 面板（资源库、事件、项目、修改记录）；助手设置弹窗（生成参数）。窗口够宽（内容 ≥1200pt）时三栏全显示，否则对话列表收起 |
| `Views/Subtitles` (§3.13) | 选成片与输出目录（NSOpenPanel）、勾选 iTT/SRT、阶段化进度、产出列表；重启后挂接运行中的导出任务 |
| `App/AppLanguage` + `Resources/Localizable.xcstrings` | 界面语言：源语言 zh-Hans + 英文翻译（String Catalog）。设置 →「界面语言」（跟随系统/中文/English）写入 App 自己的 `AppleLanguages`，重启后生效；与「AI 输出语言」独立。`String` 类型的文案（模型层标签、toast 等）用 `String(localized:)`，SwiftUI 字面量自动本地化 |
| `Views/Settings` | ⌘, 设置窗口：素材库/源文件夹/扩展名、AI 模型服务（含测试连接）、语音引擎、分析参数、维护 |

---

## 8.---

## 8. 测试策略（汇总）

**测试金字塔：**

1. **后端单元测试（pytest，主力）**
   - 编排器：注入全部假适配器，覆盖 A/B 分支、错误隔离、幂等。
   - Scanner：临时目录 + 内存仓储，覆盖过滤与去重。
   - 仓储：`:memory:` SQLite 跑真实 SQL，覆盖 CRUD/过滤/FTS。
   - LibraryWriter：临时目录真复制，验证只读原文件、目录结构、重名、保时间。
   - API：`TestClient` + 假编排/假仓储，覆盖路由与校验。
   - 全部不带标记，秒级、可进 CI。

2. **后端集成测试（pytest `-m integration`，手动/本机）**
   - 各适配器对真实 ffmpeg / Silero / whisper/Qwen3-ASR / OpenAI 兼容服务端跑，验证契约。用极短样本素材。

3. **原生界面（XCUITest，`make test-mac`）**：`macos/CutFinderUITests/` 以临时目录作为 `CUTFINDER_HOME`/`HOME` 启动 Debug App（不碰真实素材库，也不会误杀正在运行的已安装版引擎），覆盖中/英首启引导页与 ⌘1–3 切页。首次在一台 Mac 上运行时，系统会要求授权 UI 自动化（管理员密码）。另外 Debug 版内置文件命令钩子（`~/Library/Application Support/CutFinder/debug-cmd.txt`：切页、选中、搜索、`snapshot:<png>` 自渲染截图），用于手动/脚本化验证界面。

**样本素材：** `testVideo/`（gitignore）—— A-roll：`MVI_5298.MP4`；B-roll：`MVI_5368.MP4`、`DJI_20260515175239_0097_D.MP4`。集成测试直接引用这些路径（大文件跑得较慢）。另可补 1 段无内嵌时间、1 段非白名单扩展名的小样本。

---

## 9. 配置项与默认值

| 键名 | 来源 | 默认值 | 说明 |
|---|---|---|---|
| `source_folders` | JSON | 空列表 | 用户指定，可多个文件夹路径 |
| `library_path` | JSON | 空字符串 | 复制目标库目录 |
| `extensions` | JSON | `.mov .mp4 .m4v` | 扫描白名单扩展名（空格分隔）|
| `OPENAI_BASE_URL` | OS env / 全局配置 | `http://localhost:8000/v1` | OpenAI 兼容服务端 API 端点（必填）|
| `OPENAI_API_KEY` | OS env / 全局配置 | （无） | OpenAI 兼容服务端 API 密钥（必填，不进 git）|
| `text_model` | JSON | `Qwen4-35B-A3B` | A-roll 简介/标签用文本模型名（OpenAI 兼容服务端；与 `vision_model` 默认同一模型）|
| `vision_model` | JSON | `Qwen4-35B-A3B` | B-roll 画面识别用视觉模型名（OpenAI 兼容服务端）|
| `whisper_model` | JSON | `large-v3` | mlx-whisper 模型名（仅 whisper 引擎时生效）|
| `transcription_engine` | JSON | `whisper` | 语音转写引擎：`whisper`(mlx-whisper) / `qwen`(Qwen3-ASR+ForcedAligner)|
| `broll_frame_count` | JSON | `3` | B-roll 均匀抽帧数（默认每段 3 张）|
| `vad_threshold` | JSON | `0.15` | speech_ratio ≥ 阈值判 A-roll（范围 0~1）|
| `worker_concurrency` | JSON / env | `1` | 顺序处理，尊重模型显存（由服务端负责换模型）|
| `output_language` | JSON | `zh` | AI 简介/描述语言；字幕导出也沿用此值（zh=en）|
| `ui_language` | JSON(机器全局) | `en` | 初剪导演内置 Prompt / 进度文案的语言（EN/ZH），与 output_language 独立；原生 App 按实际显示的界面语言写入（启动时有变化才同步）|
| `reasoning_effort` | JSON(机器全局) | `""` | 推理强度：空（默认，不发送）/`low`/`medium`/`high`。选定后所有 chat/completions 调用带 `reasoning_effort`、打开 thinking，并在各自 `max_tokens` 上追加 16384（thinking token 计入上限；剪辑助手除外，它的上限 `cut_max_output_tokens` 已含思考）；服务端以 400/422 拒绝该字段时直接报错，不重试。实测 OMLX 接受任意取值：`low` 思考量明显减少，`medium`/`high` 与默认几乎无差别。例外：字幕断句在默认时额外在 `chat_template_kwargs` 里带 `reasoning_effort: none`，因为 Qwen4 只收到 `enable_thinking: false` 仍会思考，占满输出上限后正文被截断 |
| `subtitle_default_formats` | JSON | `["itt","srt"]` | 字幕导出 UI 默认格式选项 |
| `vocal_separation` | JSON | `false` | A-roll 转写前是否用 Demucs 去 BGM；仅影响之后 scan 的新片。字幕导出强制分离不受此项影响 |
| `qwen_max_chunk_s` | JSON | `60` | Qwen3-ASR 单段最大时长（秒，上限 300）|
| `cut_director_mode` | JSON(助手设置弹窗) | `agent` | 初剪 Agent 生成模式：`agent`=按天 scoped 工具环 / `staged`=每天一次纯 JSON |
| `cut_max_tool_rounds` | JSON(助手设置弹窗) | `0`（不限） | 初剪 Agent 单天工具调用环最大轮数（仅 agent 模式）|
| `cut_vision_budget` | JSON(助手设置弹窗) | `0`（不限） | 初剪 Agent inspect_broll 调用上限；0 = 不限（由机器性能决定）|
| `cut_critic_enabled` | JSON(助手设置弹窗) | `true` | 初剪 Agent 审片复检开关：拼好后跑一轮 critic 评主观质量 |
| `cut_effects_enabled` | JSON(助手设置弹窗) | `true` | 初剪综艺特效总开关：关掉后不再生成，导出也不带特效 |
| `cut_max_output_tokens` | JSON(助手设置弹窗) | `65536` | 剪辑助手每次模型回复的 token 上限，含思考；最少 1024 |
| `cut_lean_token_budget` | JSON(助手设置弹窗) | `0`（不限） | 初剪 **agent** 模式单日素材目录 token 上限（精简版上下文） |
| `cut_staged_token_budget` | JSON(助手设置弹窗) | `0`（不限） | 初剪 **staged** 模式单日素材目录 token 上限（完整版上下文，内联台词） |
| `cut_default_aspect_ratio` | JSON(助手设置弹窗) | `16:9` | 初剪 Agent 默认画面比例（用户可在对话中覆盖）|

---

## 10. 环境与部署（一键安装）

> **Docker 不适用**：MLX/本地 OpenAI 兼容服务端/Whisper 需直接用 Apple Metal GPU，容器内访问不到 Metal。

### 工具分工

| 工具 | 负责 |
|---|---|
| **mise** (`mise.toml`) | 钉死 Python 版本，`mise install` 一键装对版本 |
| **uv** (`pyproject.toml` + `uv.lock`) | 后端 Python 虚拟环境 + 锁定依赖，`uv sync` 精确还原 |
| **Brewfile** | 系统级 `ffmpeg`、`xcodegen`，`brew bundle` 一键装 |
| **XcodeGen + Xcode** (`macos/project.yml`) | 生成并编译原生 App 工程 |
| **Makefile** | 把上面串成少数几条命令 |

OpenAI 兼容服务端的端点与密钥通过全局配置（`~/.cutfinder/config.json`）或 OS env vars 注入，后端用 `pydantic-settings` 自动读取；缺失则启动时明确报错。

### Makefile 目标

| 命令 | 作用 |
|---|---|
| `make setup` | `mise install` → `brew bundle` → `uv sync` |
| `make mac` | `xcodegen generate` + Debug 编译并打开 App（直接用本仓库 `backend/.venv`）|
| `make models` | 拉取并缓存 `mlx-whisper` / demucs 模型（视觉/文本模型在 OpenAI 兼容服务端侧加载）|
| `make check-openai` | 探测该服务端 `/v1/models`，确认接口与所需模型就绪（含纯函数单测）|
| `make test` / `make test-unit` | 后端全量 `pytest` / 仅单元测试 |
| `make test-integration` | `pytest -m integration`（需本机 ffmpeg/whisper/Qwen3-ASR/OpenAI 兼容服务端与样本素材）|
| `make backend` | 单独起引擎（uvicorn --reload，:5081），做 API 开发用 |
| `make app` | Release 编译 + 打包 payload → `dist/CutFinder.app`（+ .dmg，可签名公证）|

**换机流程：** 装好一个本地 OpenAI 兼容推理服务器（如 OMLX） → `git clone` → 在 `~/.cutfinder/config.json`（或 OS env）中填入其 key → `mise install && make setup` → `make check-openai` → `make mac`。

---

## 11. 原生 macOS App（SwiftUI）

> 2026-12-06 起取代旧的 Swift/AppKit + WKWebView 外壳与 Vite/React Web 前端（均已删除）。界面全部原生实现，风格参照 IndexVoice；Python 引擎保持不变，作为子进程运行。

### 11.1 工程

- `macos/project.yml`（XcodeGen）：bundle `local.cutfinder.app`，macOS 14+，arm64，Swift 6（默认 MainActor 隔离），Hardened Runtime，无沙盒（需读写任意素材目录、启动 Python）。
- Info.plist 键 `CutFinderDevBackendDir`：Debug = `$(SRCROOT)/../backend`（直接用仓库后端与其 `.venv`，跳过安装）；Release 为空（走 payload）。
- `make app`（`scripts/build-app.sh`）：Release 编译 → 把 `backend/`（不含 .venv/tests）和模型下载脚本拷进 `Contents/Resources/payload` → 有 Developer ID 则签名（+ 可选公证），否则 ad-hoc 签名 → 出 .dmg。

### 11.2 引擎托管（`Backend/BackendManager` + `Runtime`）

1. **首次安装（仅 Release）**：payload rsync 到 `~/Library/Application Support/CutFinder/app` → 确保 `uv`、`ffmpeg`（有 Homebrew 自动装）→ `uv sync` → 下载 Whisper/Demucs 模型。步骤与日志在 `BackendStatusView` 显示，失败可重试/看日志。
2. **启动**：从 5080 起找空闲端口，`.venv/bin/python` 运行 uvicorn `cutfinder.api.app:app`；环境变量带 `CUTFINDER_PORT`、`CUTFINDER_PARENT_PID`（看门狗：App 消失约 1s 内引擎自退）。PID 写 `backend.pid`，下次启动先清理残留。
3. **就绪**：轮询 `GET /api/library`（90s 超时）→ 状态 `ready` → 加载素材库，并探测 OpenAI 兼容服务端（未连上/缺模型时 toast 提示）。
4. **生命周期**：关闭最后一个窗口即退出；退出时同步停掉引擎。日志写 `launch.log`（>10MB 轮转）。「服务」菜单：重启服务、打开日志文件、在 Finder 中显示素材库。

### 11.3 与引擎的约定

- 打开 / 在 Finder 中显示 / 文件夹与文件选择都用 `NSWorkspace` / `NSOpenPanel`，不再调用引擎的 `/api/open`、`/api/pick-*`（这些接口仍保留）。
- 缩略图直接按 `thumbnail_path` 读磁盘（按路径 + mtime 缓存）；关键帧图片走 HTTP。
- `CUTFINDER_LIBRARY` 环境变量可在单次运行中覆盖素材库，不持久化。

## 12. UI 设计系统（原生，`Theme/Theme.swift`）

固定浅色主题，风格参照 IndexVoice：左侧窄图标栏 + 浅灰侧栏 + 白色主区，卡片描边轻阴影。所有颜色、圆角、字体从 `Theme` 取，View 里不写死。

| Token | 值 | 用途 |
|---|---|---|
| `railBG` / `panelBG` / `mainBG` | `#F1F2F5` / `#FAFAFB` / `#FFFFFF` | 图标栏 / 侧栏与底栏 / 主区 |
| `card` / `cardBorder` / `fieldBG` / `divider` | `#FFFFFF` / `#E6E7EB` / `#F4F5F7` / `#E8E9ED` | 卡片、输入框、分隔线 |
| `text` / `text2` / `text3` | `#18181B` / `#6B6B76` / `#A1A1AA` | 主文字 / 次要 / 提示 |
| `accent` / `accentLight` / `selectedBG` | `#3B6EF5` / `#EEF3FF` / `#EEF3FF` | 主操作、选中态 |
| `rollA` / `rollB` / `rollPhoto` | `#3B6EF5` / `#0D9488` / `#8B5CF6` | A-roll / B-roll / 照片 角标与图标 |
| `success` / `warning` / `error` | `#16A34A` / `#D97706` / `#DC2626` | 状态 |
| 圆角 `rSmall` / `rMedium` / `rLarge` | 8 / 12 / 16 | 控件 / 卡片 / 大面板 |
| 布局 `railWidth` / `sidebarWidth` / `inspectorWidth` | 78 / 240 / 400 | 图标栏需容纳红绿灯按钮 |
| 字体 `title` / `body` / `caption` | 15 semibold / 13 / 11 | 系统字体（PingFang SC） |

通用组件在 `Views/Common/Components.swift`：`ToastView`、`SearchField`、`IconButton`、`PillSegmented`、`RollBadge`、`TagChip`、`FlowLayout`、`LocalImage`/`RemoteImage`、`ProgressBar`（自绘，不受窗口失焦影响）、`EmptyStateView`；按钮样式 `.primary` / `.ghost`。日期统一显示为 `yyyy/MM/dd HH:mm`（复用静态 formatter，避免主线程卡顿）。

App 图标由 `branding/app-icon-macos.swift`（CoreGraphics）绘制：蓝色渐变圆角方形 + 场记板 + 带播放键的放大镜。

---

## 13. 关键决策汇总

- **隔离手段**：六类外部依赖 + 仓储统一抽象为 `Protocol`，真实实现放 `adapters/`，业务逻辑(`pipeline/`)只依赖接口 → 模块可独立替换与测试。
- **测试边界**：单元测试一律 mock 外部依赖（仓储用内存 SQLite、LibraryWriter 用临时真文件）；真实模型/视频只在带标记的集成测试出现。
- **进度**：单 worker 顺序处理 + SSE 实时推进度；job 状态持久化以便刷新恢复。
- **幂等与纠正**：指纹去重；手动纠正的 A/B 标 `manual`，重扫不被覆盖。
- **预留扩展点**：关键帧建议可复用 `FrameExtractor` + `VisionTagger`；字幕导出（§3.13）复用 `Transcriber` + 纯逻辑格式化器；初剪导演（§3.15）复用 `CatalogRepository` + OpenAI 兼容服务端 client，均作为独立工具挂在 Worker/SSE 上。

---

## 14. 待办 / 需后续确认

- 暂无。

*本文档为实现前的详细设计，确认后进入实现计划阶段。*
