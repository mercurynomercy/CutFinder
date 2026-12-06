# CutFinder

<p align="center">
  <img src="branding/full-logo.png" alt="CutFinder logo" width="200"/>
</p>

## 截图

<p align="center">
  <img src="docs/images/example.png" alt="CutFinder UI — 按日期分组的缩略图墙、筛选面板与详情面板"/>
</p>

<p align="center">
  <img src="docs/images/ai_rough_cut.png" alt="CutFinder 初剪导演（beta）—— 左侧对话、右侧按日期分章的分镜表（含时码与缩略图）"/>
  <br/>
  <em>初剪导演（beta）—— 对话描述需求，得到按日期分章的分镜表。</em>
</p>

> 本地运行的 Vlog 视频素材（footage）智能分类与检索工具。灵感来自 [Argus](https://github.com/discoposse/argus)。

**English docs → [README.md](./README.md)**

把一堆 A-roll（有中文解说）和 B-roll（纯空镜）自动**分类、打标签、生成简介与缩略图**，让你之后能按日期 / 类型 / 标签 / 台词快速找回任意一段素材。面向 macOS（Apple Silicon）+ Final Cut Pro 工作流，**全程离线、AI 全本地**。

> ### ⚠️ 仅支持 Apple Silicon（M 系列）芯片的 Mac（M1 及以上）
> CutFinder **只能跑在 M 系列芯片的 Mac 上**。所有模型都在本地运行 —— 文本/视觉模型经本地 **OpenAI 兼容推理服务器**（[OMLX](https://github.com/jundot/omlx) 是本项目开发时依据的参考实现，基于 MLX；LM Studio、Ollama 的 OpenAI 兼容接口、vLLM 同样可用），`mlx-whisper` / Qwen3-ASR + ForcedAligner（语音，基于 Apple 的 MLX 框架）**都只支持 Apple Silicon**。Intel Mac、Windows、Linux **均不支持**。

---

## 快速开始 —— `make app`

CutFinder 是一个原生 **SwiftUI** Mac App（`CutFinder.app`，源码在 [`macos/`](./macos)）：它把 Python 分析引擎作为子进程在后台运行，并在**首次启动时自建所需的一切**。一条命令即可构建。

> **有一个前置依赖装在 .app 之外：** 一个本地 **OpenAI 兼容模型服务器** —— [OMLX](https://github.com/jundot/omlx) 是本项目开发时依据的参考实现（LM Studio、Ollama 的 OpenAI 兼容接口、vLLM 同样可用）。装好其中一个并加载 `Qwen3.6-35B-A3B`（文本）+ `Qwen3-VL-8B`（视觉）。CutFinder 首次运行会检测它，**缺失时会引导你安装** —— 没有它，扫描 / 转写 / 缩略图仍可用，只有 A-roll 简介和 B-roll 打标需要它。

### 1. 构建 App

```bash
git clone <repo> && cd CutFinder
make app          # → dist/CutFinder.app（以及 dist/CutFinder.dmg）
```

`make app` 用 **XcodeGen** 生成 Xcode 工程并以 Release 编译，再把 Python 引擎源码打进 App。**构建机**需要 **Xcode**（Swift 6）和 `xcodegen`（`brew install xcodegen`，`make setup` 也会装）。运行*已构建好*的 `.app` 两者都不需要。

### 2. 安装与首次启动

把 `dist/CutFinder.app` 拖到 `/Applications`，双击即可：

- **首次启动会自建运行环境。** 原生安装界面会显示进度：同步运行时、安装 `uv` 与 `ffmpeg`（有 Homebrew 时自动 `brew install`，否则引导你安装）、创建 Python 环境（`uv sync`）、下载 Whisper + Demucs 模型（约 3GB）。之后启动是秒开。
- **引擎随 App 自动启动**。左侧图标栏底部的芯片图标是它的状态灯（绿 = 正常，悬停可看状态和端口）；**「服务」菜单**可重启引擎、打开日志文件、在 Finder 中显示素材库。
- **标准 Mac App 行为** —— 原生菜单与快捷键；关闭最后一个窗口或 ⌘Q 会退出 App 并干净地停掉引擎（父进程看门狗保证引擎不会残留）。
- 运行环境写在 `~/Library/Application Support/CutFinder/`（**不写进 .app 包内**，便于更新/签名）；日志在同目录 `launch.log`。

> **未签名的开发版？** 当本机有 Developer ID 签名身份时，`make app` 会用 **Hardened Runtime** 签名（设置了 `CUTFINDER_NOTARY_PROFILE` 时还会公证 + staple）；否则产出未签名的开发版，首次打开需「**右键 → 打开**」放行。因为 Python 环境与模型都在包外，只需签 Swift 二进制（没有 Developer ID 时做 ad-hoc 签名，供本机使用）。

### 3. 开始使用

> 界面目前**只有中文**（旧 Web 版的中英切换还没移植）。AI 输出语言仍可选。

1. **配置 AI 服务** —— **设置（⌘,）→ AI 模型服务** → 填入 Base URL / API key / 模型名 → **测试连接** → 保存。存到 `~/.cutfinder/config.json`（**全机共享**；语音引擎、Whisper 模型、人声分离 / 自动关键帧开关也存在这里）。
2. **绑定素材库** —— 首次启动会请你选一个素材库文件夹（之后可在筛选栏底部点 **切换**，或在 **设置 → 素材** 里更改）。整理后的副本、缩略图和 SQLite 目录都放在这里（全在 `<library>/.cutfinder/` 下）。**即时生效，无需重启**。
3. **添加源文件夹并扫描** —— 在 **设置 → 素材** 添加素材文件夹，然后点 **扫描**（⌘R）。每个新片段会被判定 A-roll/B-roll、转写/打标、生成缩略图，并复制到 `<library>/YYYY-MM-DD/A-roll(或 B-roll)/`。**照片（`.jpg/.jpeg/.png/.heic`）也会一并入库** —— 作为独立的 **照片** 类型，复制到 `<library>/YYYY-MM-DD/photos/`。重新扫描只处理新文件（按指纹去重）—— 原始文件永不改动。
4. **浏览、检索、纠正** —— 缩略图墙按拍摄日期分组；可搜索（⌘F），并按类型、日期、标签筛选。选中一个片段会在右侧打开详情面板：修正判错的 A/B 或标签（改动会被记住）、生成剪辑点建议、查看转写。
5. **初剪与字幕** —— 在「粗剪导演」（⌘3）对话生成分镜表；在「字幕导出」（⌘4）为成片导出 Final Cut Pro 原生的 **iTT + SRT**。

> 想从源码运行（用于开发）？见下方[从源码运行](#从源码运行开发)。

---

## 它能做什么

- **原生 Mac App**：SwiftUI、浅色界面；左侧图标栏对应五个区域（素材库 / 任务队列 / 粗剪导演 / 字幕导出 / 后端日志，⌘1–⌘5），另有设置（⌘,）。缩略图直接从磁盘读取；打开 / 在 Finder 中显示 / 文件夹选择都是系统原生的。
- **自动区分 A-roll / B-roll**：检测有无人声解说（Silero VAD），可手动纠正且会被记住。
- **A-roll 简介 + 标签**：由可选的语音引擎转写中文解说 → Qwen 文本模型总结，转写全文一并保存可搜索。
- **语音引擎可选（Whisper 或 Qwen3-ASR + ForcedAligner）**：在「设置」里选择；该选择会作用于**所有** A-roll 语音处理（转写、关键帧、字幕导出）。中文 / 中英混合推荐用 Qwen 组合：文本更准，且经本地强制对齐得到真实的逐字时间戳（不会像 whisper 那样时间轴漂移），按 VAD 切段因此能处理超长视频。详见 [模型服务](#模型服务)。
- **B-roll 画面标签 + 描述**：抽帧交给视觉模型识别画面内容。
- **照片入库**：静态照片（`.jpg/.jpeg/.png/.heic`；HEIC 经 `pillow-heif` 解码）与视频一起扫描，作为独立的 **照片** 类型入库：把一张 JPEG 预览交给视觉模型出描述 + 标签，按 EXIF 拍摄时间归档（缺失则回退文件时间），原图复制到 `<library>/YYYY-MM-DD/photos/photo-0001.ext`。照片没有转写、关键帧、重分析。支持的照片后缀可在「设置」里编辑。
- **AI 输出语言可选**：简介/画面描述可在「设置」页切换**中文 / 英文**（默认中文）。
- **按拍摄日期 + 类型自动归档并重命名**：复制到 `库/YYYY-MM-DD/A-roll(或 B-roll)/`（照片在 `.../photos/`），并按类型顺序重命名为 `A-0001.ext` / `B-0001.ext` / `photo-0001.ext`（每个日期/类型目录各自计数）。即使 AI 分析失败，原文件仍按日期+类型归档（状态标为 `partial`），AI 简介/标签为尽力而为。详情面板同时显示素材库副本路径和原始源路径，各带一个「在 Finder 中显示」按钮。
- **缩略图墙 + 多维检索**：按拍摄日期**分组展示**（每个日期一个区块，带粘性日期标题），每个日期区块可折叠。搜索框按文件名 / 简介 / 描述 / 标签即时过滤；筛选栏（⌘\\ 隐藏）支持按类型 / 月份日期 / 标签筛选，以及按拍摄日期的新/旧排序；标签过滤按使用频率排序、可搜索、超量折叠。分析未完成的片段（`partial`）在缩略图上有「部分」标记，一眼可辨。
- **片段详情面板**：选中缩略图后在右侧打开详情面板；AI 简介/描述为只读，标签可编辑（增删），纠正会被记住。
- **一键打开 / 在 Finder 中查看**：双击卡片（或用悬停播放按钮 / 右键菜单）用默认播放器打开视频；日期分组标题可一键在 Finder 中打开该日期文件夹。
- **重新分析单个片段**：换模型或结果不佳时一键重跑 AI，保留你的手动纠正与标签。分类判错时，可在详情面板切换 A/B 类型——副本会自动**移动**到正确的 A-roll/B-roll 目录并重命名，`library_path` 同步更新。
- **关键帧推荐（剪辑切点 + 精选帧）**：为每段素材给出最多 N 条（默认 3，可配置）排序的剪辑建议——**A-roll 由文本模型基于转写选段**、**B-roll 由 Qwen3-VL 基于采样帧挑选**，每条含 in/out 时码、代表帧与一句理由。扫描完成后可自动排队（设置开关，**默认关**，因其最贵），也可在详情面板按需生成；画廊卡片有「已有建议」角标。
- **初剪导演 —— 对话式分镜表（beta）**：在对话框里描述你想要的成片（日期范围、目标时长、画面比例、风格/节奏），本地 Qwen 文本模型就会基于已编目素材产出一份精确到片段内 in/out 的**分镜表**：**按拍摄日期分章**、每天内**按真实拍摄时间线排序**，以 A-roll 解说为叙事主线（依据转写选段）、配 B-roll 空镜插空。界面为**三栏**：左侧对话列表、中间对话区、右侧实时/完成后的按日期分章分镜表（点缩略图播放片段，右键可跳到素材库中的该片段）。每行显示该片段的日期与文件名，方便快速找素材；整份可一键**复制为 Markdown** 贴进剪辑软件。日期/时长/比例等参数直接从你的消息里解析，生成时**每个拍摄日期跑一个 scoped 工具环**（按需深挖转写、现场看 B-roll 画面）以保证本地模型的稳定性，并**实时显示进度、已完成日期的分镜先展示**（跑完后进度轨迹折叠成一行「生成过程（N 步）」，可点开看完整日志）。**当请求存在歧义**（多日期素材库却没给日期范围，或没给目标时长）时，导演会以可点击的选项 chip 提出一个简短的澄清问题，而不是瞎猜；选中后会精确从该日期工具环暂停的位置继续生成。后续多轮「增加某天 / 重做 5/3」会**并入**已有分镜表而非整体替换；还可开启**审片复检**（默认关）拼好后再评一遍主观质量并对点名日期重做一轮。**导演 Prompt** 与这些生成参数都在「导演设置」弹窗里编辑（并可一键恢复自带默认）。全程**只读编目**，不渲染、不导出剪辑工程。**目前为 beta，会持续改进。**
- **片段拍摄日期显示**：缩略图卡片和详情面板均展示片段的拍摄时间（优先使用嵌入 capture time，回退到文件创建时间）。
- **任务队列管理**：单独的「任务队列」页可查看所有扫描/重分析任务，支持删除、重试失败项、全局暂停/恢复；队列暂停时扫描会自动提示并可选恢复。正在运行的扫描/关键帧任务会在素材库底部显示进度条，左侧「任务队列」图标也会出现活动小圆点。
- **进度不会丢**：切换页面或重启 App 后，字幕导出和粗剪导演会自动重新挂接到引擎里仍在跑的任务，不必重新触发。
- **设置 → 维护**：一个专门的分区集中了日常维护操作——**「清理已删除的文件」**会在二次确认后清掉你直接从素材库目录删除的副本所残留的目录记录（及缩略图/关键帧），若素材库不可达（如外接盘未挂载）则跳过而不是误删整个目录；这里还有一个打开**后端日志**页的入口。原始源文件永不被动。
- **运行时绑定素材库**：首次启动选一个文件夹，之后可随时切换，**即时生效、无需重启**（`CUTFINDER_LIBRARY` 环境变量可在单次运行中临时覆盖，不会持久化）。
- **任务完成后自动刷新**：任务完成后自动刷新缩略图墙和当前打开的详情面板，无需手动操作。

### 不破坏原素材（核心约束）

- **原文件只读**，所有整理只发生在复制出来的新素材库里。
- **拍摄时间永不改变**（内嵌 QuickTime/EXIF 时间不被写）。复制保留文件的修改/访问时间，并在 macOS 上额外保留**创建时间**（birth time），重命名/重定位均为同卷 rename，不改任何时间戳。
- **离线**，素材不出本机。
- **幂等**，重扫只处理新文件（指纹去重），不重复复制。

---

## 架构概览

```
原生 App (SwiftUI，macos/) —— 托管引擎进程（父进程看门狗）
   │ HTTP (REST)，127.0.0.1，从 5080 起找空闲端口
API 层 (FastAPI，薄)
   │  create_app() 把真实适配器装配到可变 LibraryContext（库可运行时热绑定）
编排层 (Pipeline Orchestrator + 后台队列/SSE 进度)
   │  只依赖接口(Protocol)
适配器层 ── ffmpeg/ffprobe · Silero VAD · mlx-whisper / Qwen3-ASR+ForcedAligner · OpenAI 兼容服务端(文本+视觉) · Pillow(照片) · SQLite
```

每个外部依赖都藏在接口后面，业务逻辑只依赖接口 → 模块可独立替换与测试。详见 [`docs/detailed-design.md`](./docs/detailed-design.md)。

### 模型服务

| 用途                     | 模型                                                        | 运行方式                    |
| ------------------------ | ---------------------------------------------------------- | --------------------------- |
| A-roll 简介/标签（文本） | `Qwen3.6-35B-A3B`                                          | 本地 OpenAI 兼容服务端（`/chat/completions`）|
| B-roll 画面识别（视觉）  | `Qwen3-VL-8B`                                              | 同一服务端，base64 传帧 |
| 照片描述 + 标签（视觉）  | `Qwen3-VL-8B`                                              | 同一服务端，照片的 JPEG 预览以 base64 传入 |
| A-roll 语音转写          | **语音引擎，「设置」里可选：** `mlx-whisper`（默认 `mlx-community/whisper-large-v3-mlx`）**或** Qwen3-ASR + ForcedAligner（`mlx-community/Qwen3-ASR-1.7B-8bit` + `Qwen3-ForcedAligner-0.6B-8bit`） | 独立本地进程（服务端不托管音频） |
| A/B 人声检测             | Silero VAD                                                 | 本地                        |

文本与视觉模型都由**本地 OpenAI 兼容服务端**托管——任何暴露标准 `/chat/completions` 接口的服务端都可用。[OMLX](https://github.com/jundot/omlx) 是本项目开发时依据的参考实现（Apple Silicon 本地推理服务器，菜单栏 App）；LM Studio、Ollama 的 OpenAI 兼容接口、vLLM 同样可用。模型通过同一接口的 `model` 名切换，服务端负责加载/卸载与内存管理（LRU 淘汰、pin、按模型 TTL），因此两个模型可同时常驻。

**语音引擎（设置 → 语音引擎）。** 一个选项决定**所有** A-roll 语音处理 —— 编目转写、关键帧推理、字幕导出：

- **Whisper** —— `mlx-whisper` large-v3，英文较稳。
- **Qwen3-ASR + ForcedAligner**（中文 / 中英混合推荐）—— Qwen3-ASR 的中文文本远比 whisper 准确，ForcedAligner 给出真实的逐字时间戳，因此长片段的字幕也不会像 whisper 那样越到后面越漂移。音频先按静音（Silero VAD）切成片段（默认 60 秒，上限 300 秒 —— 对齐器单段只能标注约 400 秒内的时间戳），所以能处理任意长度的视频。两个模型都通过 `mlx-audio` 本地运行（OpenAI 兼容服务端无法经 HTTP 托管对齐器——`/audio/transcriptions` 没有 text 参数）。

> ⚠️ 模型名必须与你服务端实际加载的 id 完全一致。默认视觉模型为 `Qwen3-VL-8B`；如你的服务端暴露的是带后缀的 id，请在「设置」页或 `<库>/.cutfinder/config.json` 里改 `vision_model` / `text_model`。

---

## 要求 (Requirements)

### 必需

| 依赖                                                 | 说明                                                                                                           |
| ---------------------------------------------------- | -------------------------------------------------------------------------------------------------------------- |
| **macOS + Apple Silicon**                            | AI 推理依赖 Metal GPU，无法在 Docker / x86_macOS 上运行                                                        |
| 本地 **OpenAI 兼容模型服务器**                        | 暴露 `/chat/completions` 接口；[OMLX](https://github.com/jundot/omlx) ≥ 0.1 是参考实现（Apple Silicon 菜单栏 App），LM Studio / Ollama / vLLM 同样可用，需预加载 `Qwen3.6-35B-A3B`（文本）和 `Qwen3-VL-8B`（视觉）两个模型 |
| [uv](https://docs.astral.sh/uv/)                     | Python 依赖管理（`pip install uv`）                                                                            |
| **Python ≥ 3.12**                                    | uv 会自动按 `mise.toml` 拉取 3.12 虚拟环境                                                                     |
| **Xcode**（Swift 6）+ [XcodeGen](https://github.com/yonaskolb/XcodeGen) | 仅从源码构建 App 时需要（`brew install xcodegen`）                                                |
| [ffmpeg](https://ffmpeg.org/) (`ffprobe` + `ffmpeg`) | 视频元数据提取与缩略图生成（Homebrew: `brew install ffmpeg`）                                                  |

### 可选

- [mise](https://mise.jdx.dev/) — 自动管理 Python 版本（`mise.toml`）
- [Homebrew](https://brew.sh/) — 用于安装 ffmpeg / OMLX（或你选用的 OpenAI 兼容服务端）

> ⚠️ **AI 推理必须原生运行**，不能跑在 Docker 容器里。

---

## 从源码运行（开发）

> 用于日常开发。若只是想**使用** CutFinder，请改用 [`make app`](#快速开始--make-app) 构建原生 App。

### 1. 安装依赖

```bash
git clone <repo> && cd CutFinder
make setup                      # mise install + brew bundle（ffmpeg、xcodegen）+ uv sync
```

> 没有 mise？先 `brew install mise`，或直接 `cd backend && uv sync`（含 pytest / mypy / ruff）。

### 2. 构建并运行 App

```bash
make mac
```

它会生成 Xcode 工程、编译 **Debug** 版并打开。Debug 版跳过环境安装，直接运行**本仓库的 `backend/.venv`**，所以改了后端代码后重启即可生效（「服务 → 重启服务」只重启引擎）。也可以先 `xcodegen generate`，再用 Xcode 打开 `macos/CutFinder.xcodeproj`。

然后按上面[开始使用](#3-开始使用)在 App 里配置 OpenAI 兼容连接并绑定素材库。也可以在 shell 里 `export OPENAI_BASE_URL` / `OPENAI_API_KEY`。

> **优先级**（高→低）：**设置里的全局配置**（`~/.cutfinder/config.json`）> **系统环境变量**。设置里存的值始终生效；环境变量只用于填设置尚未配置的键。（已不再使用 `.env` 文件。）

### 3. 验证服务端就绪

```bash
make check-openai                # 校验文本/视觉模型是否已加载
# → OpenAI-compatible server OK — models: [...]
#   All required text/vision models are present.
```

> `make check-openai` 与应用用同一套优先级解析凭据（`~/.cutfinder/config.json` > 系统环境变量）。

### 单独运行引擎（做 API 开发时）

```bash
make backend                     # uvicorn --reload，http://localhost:5081
# 或：cd backend && CUTFINDER_LIBRARY=/path/to/library uv run uvicorn cutfinder.api.app:app --reload --port 5081
```

未绑定素材库时引擎照常启动，但素材库相关接口返回 503，直到绑定一个库。

### 下载模型（首次使用前，可选预热）

```bash
make models                     # 预下载 mlx-whisper large-v3-mlx + Demucs htdemucs
```

模型会下载到项目的 **`models/` 目录**（已 gitignore）。其实**无需手动运行**——首次使用时会自动下载：whisper 到 `models/whisper/`、Demucs 到 `models/demucs/`，选择 **Qwen** 语音引擎时 Qwen3-ASR + ForcedAligner 到 `models/qwen/`。`make models` 只是提前预热默认模型，免得首次运行卡在下载上。无需配置任何路径。

---

## 测试

### 后端（pytest）

```bash
cd backend

uv run pytest tests/unit             # 仅单元测试（630 项，无需外部服务，秒级）
uv run pytest -m integration         # 集成测试（需真实 OpenAI 兼容服务端 / ffmpeg / 样片）
uv run mypy cutfinder/               # 类型检查（strict，clean）
uv run ruff check cutfinder/         # linting（clean）
```

集成测试在缺少 OpenAI 兼容服务端 / 样片时会**自动 skip**，不会误报失败。要真正跑 AI 链路，先配好服务端连接（设置页或环境变量），再：

```bash
cd backend
uv run pytest -m integration
```

### Makefile 快捷命令

```bash
make test-unit         # 后端单元测试（快，tests/unit，无外部依赖）—— 日常用这个
make test              # 后端全量（含 -m integration；配好 OpenAI 兼容服务端时会真跑，可能慢/挂起）
make test-integration  # 仅跑 -m integration（需 ffmpeg + 已配置的 OpenAI 兼容服务端）
```

原生 App 暂无自动化 UI 测试；改界面后用 `make mac` 实际运行验证。

### 已知遗留项（不影响运行）

- 真实集成测试中**视觉/文本打标的输出文本可能中英混杂**（Qwen3-VL-8B / 文本模型的模型/prompt 表现，非适配器 bug）；结构化结果（description/summary + tags）始终有效。
- **AI 简介为非确定性**：调用 OpenAI 兼容服务端时使用 `temperature=0.7`（并已去掉会让量化模型陷入复读循环的严格 `json_schema`，改为宽松解析），对清晰素材稳定，对**噪声/含糊音轨**的边缘片段可能无法生成简介 —— 此时片段仍会被归档（状态 `partial`），可手动重分析。

---

## 文档

- [架构总览图 `docs/architecture.svg`](./docs/architecture.svg) —— 一页看懂全栈（PNG 导出版：[`docs/architecture.png`](./docs/architecture.png)）
- [需求文档 `docs/proposal.md`](./docs/proposal.md) —— 目标、需求、范围、技术选型
- [详细设计 `docs/detailed-design.md`](./docs/detailed-design.md) —— 模块、接口、数据模型、API、测试与部署
- 原生 App 源码 [`macos/`](./macos) —— SwiftUI 界面、API 客户端与引擎启动器；设计 token 在 `macos/CutFinder/Theme/Theme.swift`
- [任务清单 `docs/tasks/README.md`](./docs/tasks/README.md) —— 各模块最小任务与总体进度
- [`CLAUDE.md`](./CLAUDE.md) —— 给 AI 协作者的项目约束与架构速览

> 品牌图源在 `branding/`（macOS App 图标由 `branding/app-icon-macos.swift` 绘制）。
