# CutFinder

<p align="center">
  <img src="branding/full-logo.png" alt="CutFinder logo" width="200"/>
</p>

## 截图

<p align="center">
  <img src="docs/images/example.png" alt="CutFinder UI — 按日期分组的缩略图墙、筛选面板与详情面板"/>
</p>

> 本地运行的 Vlog 视频素材（footage）智能分类与检索工具。灵感来自 [Argus](https://github.com/discoposse/argus)。

**English docs → [README.md](./README.md)**

把一堆 A-roll（有中文解说）和 B-roll（纯空镜）自动**分类、打标签、生成简介与缩略图**，让你之后能按日期 / 类型 / 标签 / 台词快速找回任意一段素材。面向 macOS（Apple Silicon）+ Final Cut Pro 工作流，**全程离线、AI 全本地**。

> ### ⚠️ 仅支持 Apple Silicon（M 系列）芯片的 Mac（M1 及以上）
> CutFinder **只能跑在 M 系列芯片的 Mac 上**。所有模型都在本地运行 —— 文本/视觉模型经本地 **OpenAI 兼容推理服务器**（[OMLX](https://github.com/jundot/omlx) 是本项目开发时依据的参考实现，基于 MLX；LM Studio、Ollama 的 OpenAI 兼容接口、vLLM 同样可用），`mlx-whisper` / Qwen3-ASR + ForcedAligner（语音，基于 Apple 的 MLX 框架）**都只支持 Apple Silicon**。Intel Mac、Windows、Linux **均不支持**。

---

## 快速开始 —— `make app`

CutFinder 是一个原生 **SwiftUI** Mac App（`CutFinder.app`，源码在 [`macos/`](./macos)）：它把 Python 分析引擎作为子进程在后台运行，并在**首次启动时自建所需的一切**。一条命令即可构建。

> **有一个前置依赖装在 .app 之外：** 一个本地 **OpenAI 兼容模型服务器** —— [OMLX](https://github.com/jundot/omlx) 是本项目开发时依据的参考实现（LM Studio、Ollama 的 OpenAI 兼容接口、vLLM 同样可用）。装好其中一个并加载 `Qwen4-35B-A3B` —— 现在一个多模态模型同时服务文本与视觉。CutFinder 首次运行会检测它，**缺失时会引导你安装** —— 没有它，扫描 / 转写 / 缩略图仍可用，只有 A-roll 简介和 B-roll 打标需要它。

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
5. **初剪与字幕** —— 在「剪辑助手」（⌘3）对话生成粗剪并直接送进 Final Cut Pro，再用一句话改特效和剪辑；在「字幕导出」（⌘4）为成片导出 Final Cut Pro 原生的 **iTT + SRT**。「**封面生成**」（⌘6）把成片做成拼贴风 16:9 封面。「**特效库**」（⌘7）列出粗剪能用的全部特效，可看预览、单独开关。「**音效库**」（⌘8）存放你自己的音效。

> 想从源码运行（用于开发）？见下方[从源码运行](#从源码运行开发)。

---

## 它能做什么

- **原生 Mac App**：SwiftUI、浅色界面；左侧图标栏对应八个区域（素材库 / 任务队列 / 剪辑助手 / 字幕导出 / 后端日志 / 封面生成 / 特效库 / 音效库，⌘1–⌘8），另有设置（⌘,）。缩略图直接从磁盘读取；打开 / 在 Finder 中显示 / 文件夹选择都是系统原生的。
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
- **关键帧推荐（剪辑切点 + 精选帧）**：为每段素材给出最多 N 条（默认 3，可配置）排序的剪辑建议——**A-roll 由文本模型基于转写选段**、**B-roll 由 Qwen4 基于采样帧挑选**，每条含 in/out 时码、代表帧与一句理由。扫描完成后可自动排队（设置开关，**默认关**，因其最贵），也可在详情面板按需生成；画廊卡片有「已有建议」角标。
- **剪辑助手 —— 用对话生成粗剪（beta）**：在对话框里描述你想要的成片（用哪些素材、目标时长、视频类型、画面比例、风格/节奏），本地 Qwen 文本模型就会基于已编目素材产出一份精确到片段内 in/out 的**分镜表**：按拍摄日期分章（口播按话题），剪法由你选的视频类型决定。界面依次是对话列表、对话区，以及右侧的 **Final Cut Pro** 面板（选资源库、事件和项目，下面是修改记录）。剪辑笔记和「需要你处理」的事（如缺的镜头、没用上的素材）显示在对话里粗剪那条回复下面，分镜表可一键**拷贝为 Markdown**。日期/时长/类型/比例等参数直接从你的消息里解析（「上周末」「两三分钟」这类说法交给本地模型理解，日期和数字由代码校验），生成时**每个拍摄日期跑一个 scoped 工具环**（按需深挖转写、现场看 B-roll 画面）以保证本地模型的稳定性，并**实时显示进度**（每一轮的生成过程随对话保存：按天分组，含审片意见和被替换的旧笔记；跑完后折叠成一行，切换对话或重启后也能点开看）。**剪之前先问清楚**：没说的参数会在**一张卡片**里一次问完——素材日期（最近一次拍摄 / 最近 7 天 / 指定日期，从新到旧并标片段数）、时长（3 / 5 / 10 分钟、不限，或自己填如「90 秒」）、视频类型（vlog、口播，或「其他」并描述一下，如产品开箱）；点选项或直接打字都行。口播和其他还会问**每天内的镜头顺序**：按拍摄时间，或按话题重排（默认：口播按话题，其他按时间）；vlog 一律按拍摄时间，聊天里已经说过顺序（「口播，按顺序」）就不再问。**三种剪法**：*vlog* 按拍摄时间讲一段经历，A-roll 解说为主线配 B-roll，每个 B-roll 要么**盖在口播上**（画面印证正在说的话，口播声音继续），要么**单独成段**；*口播* 只用说话的画面，删口误、语气词和重复，保留开头引子和结尾总结，超时长就整段删次要内容，按话题分章，**默认不用 B-roll**，除非你明确要求；*其他* 按你的描述决定结构，有解说就以解说为主线。你在对话里提的要求优先于这些剪法。生成途中助手也可能停下来提问，回答后从该天的工具环继续。后续多轮「增加某天 / 重做 5/3」会**并入**已有分镜表而非整体替换；**审片复检**（默认开）会在拼好后再评一遍主观质量并对点名日期重做一轮。Prompt 内置、按视频类型选用；生成参数在「助手设置」弹窗里编辑。全程**只读编目**，不渲染视频。选好资源库和事件后，粗剪一生成就会作为一个**新项目**送进 Final Cut Pro（需要 13 或更新版本，资源库开着也可以）：单独成段的镜头按顺序硬切排在主故事情节上，盖在口播上的镜头作为**静音的连接片段**放在 A-roll 上方，每章首个镜头打章节标记（不含转场、音乐、字幕）。项目分辨率与帧率取占镜头时长最多的格式，素材引用的就是分镜表记录的那些文件。**目前为 beta，会持续改进。**
- **剪辑助手 —— 用一句话改 Final Cut Pro 项目里的特效和剪辑（beta）**：选好项目后直接说「1:30–1:46 加个特效」「2:10 换成震屏」「换一个」「去掉 2:21 的特效」。没指定特效时，本地模型看这段的台词和画面选一个；一段默认只加一个。每次都读 Final Cut Pro 里的最新版本，生成一个**新项目**（`原名 · 助手 v2`），原项目不动，你手动做的调色、剪辑和字幕都保留。还不能通过对话改字幕和调色。需要 Final Cut Pro 13。
  - **叠几个特效**：「1:30 加大眼、下雨和一行花字：真好看」会叠在同一处，「1:30 再加个星星」叠在已有的上面。只有点名时才叠；花字只留一行。会移动画面或把人放大的（推镜、震屏、问号大头、跟踪大头、定格等）不能和别的叠，会对不准脸，助手会说明。
  - **没用上的 A-roll**：初剪完成后，每天的说明卡片下面会列出没用上的口播素材：画面、时间、说了什么，以及逐条理由。理由是剪完后由本地模型只对照台词写的，请以台词和画面为准；对不上的会标「理由存疑」。值得复看的排在前面，说重复的可以和留用的那条并排播放，说明里的素材名点一下就能播放。点「加回」会按拍摄时间放进初剪，其他镜头不变；然后可以送成新项目，也可以插进当前的 Final Cut Pro 项目并保留你的改动（先列出位置等你确认）。旧的初剪可以点「补写理由」。没用上的 B-roll 不列。
  - **你自己的音效**：「1:30 加一个偷袭的声音」「我说太贵了的地方加个合适的音效」，之后可以说「小声一点」「晚 0.5 秒」「换一个」「去掉」。声音来自你的音效库（⌘8），响度已调匀。你不说就不加，粗剪也不用。剪口碰到的音效会去掉，并问你要不要重新加上。带画面的反应（「1:30 加个 nice」）会全屏盖住一两秒，说话声继续；说「只要声音」就不带画面。字卡（「第 3 段前面插个五小时后的字卡」）插在两段之间，片子会变长，所以先列出来等你确认。
  - **给特效换声音**：说「以后乌云都用偷袭这个声音」，或在特效库的卡片上用「声音」菜单选一个，以后加这个特效（包括粗剪）都用它代替自带的音效。已有的项目不会自己变，助手会列出这个特效在哪几处，问你要不要换。「2:34 推镜的声音换成偷袭」只换那一个；「乌云恢复原来的声音」就换回去。
  - **改已有特效**：「2:21 特效去掉花字」「花字改成……」「只留星星，放到人物后面」（新加的特效在 Final Cut Pro 里拆成几层，例如「闪亮大眼」是大眼、星星、花字三个视频，可以各自删、挪、缩放、缩短；「紫色思考云」这类整体的仍是一个。以前加的单层特效只能整个换、去掉。目前只有星星能放到人后面；大眼、星星、乌云、雨等 9 样也能按名字单独加：「1:30 加个星星」，粗剪不会自动用单件）。没提到的保持原样。单独的「花字」特效只出一行字，不改画面，可以说「加个粉色花字：今天真好看」「改成白色」。其他特效的颜色，以及大小、位置、早晚、时长、指定哪个人还不能改，助手会直接说明并列出能改的，不生成新版本，也不拿别的特效顶替。
  - **剪辑**：「删掉 2:10 到 2:15」「第 3 段结尾剪掉 2 秒」「在 1:10 切一刀」「把第 5 段挪到最前面」，一次可以说好几处。先列出清单（删掉了哪些话、剪口是不是在半句话中间、会连带影响什么），可以试听剪口、去掉某几条，**点「应用」才动手**。后面的内容默认往前接，字幕和叠加画面跟着走，音乐不断开；压在剪口上的特效整组去掉，再问你要不要重新加。剪完不会自己加特效。片段只能剪短，不能放长；按内容找口误、停顿还不行。
  - **发图**：点「图片」、粘贴或拖入最多 4 张截图，本地视觉模型找出特效库里最接近的一个；没有接近的会直接说没有，不改项目。震屏、推近这类动作从静态图看不出来，请直接说名字。全新的特效仍要另写渲染代码和画原创素材。
  - **记忆**：说「记住：vlog 一般 5 分钟左右」或「以后不要用震屏」就会记下，以后粗剪和加特效都会参考；点「记忆」可查看、修改、删除。只存在本机 `~/Library/Application Support/CutFinder/assistant-memory.json`，所有素材库共用。
  - **不限次数**：每天的工具轮数、看画面次数和送进模型的内容默认不限；单次模型输出默认 65536 token（含思考）。都可在「助手设置」里改。思考强度跟随「设置」里的「推理强度」。
- **片段拍摄日期显示**：缩略图卡片和详情面板均展示片段的拍摄时间（优先使用嵌入 capture time，回退到文件创建时间）。
- **任务队列管理**：单独的「任务队列」页可查看所有扫描/重分析任务，支持删除、重试失败项、全局暂停/恢复；队列暂停时扫描会自动提示并可选恢复。正在运行的扫描/关键帧任务会在素材库底部显示进度条，左侧「任务队列」图标也会出现活动小圆点。
- **进度不会丢**：切换页面或重启 App 后，字幕导出和剪辑助手会自动重新挂接到引擎里仍在跑的任务，不必重新触发。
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

CutFinder 由两个进程组成：**原生 SwiftUI App**（`macos/CutFinder/`）和 **本地 Python 引擎**（`backend/cutfinder/`，FastAPI + uvicorn）。引擎由 App 作为子进程启动，二者通过 `127.0.0.1` 上的 REST 和 SSE 通信。所有 AI 推理都在本机完成：文本和视觉请求发给本地 OpenAI 兼容服务端，语音识别、VAD 和人声分离在引擎进程内运行。

```
┌─ 原生 App (SwiftUI, macos/CutFinder) ───────────────────────────────────────────┐
│  Views（素材库 · 任务队列 · 剪辑助手 · 字幕导出 · 后端日志 · 设置）             │
│  AppState / CutplanModel / SubtitlesModel  ──  APIClient (async URLSession)     │
│  BackendManager：从 5080 起找空闲端口启动 uvicorn，父进程看门狗，               │
│                  健康轮询，首次运行环境准备 (Runtime.swift)                     │
└──────────────────────────────┬──────────────────────────────────────────────────┘
                               │ HTTP REST /api/*  +  SSE /api/jobs/{id}/events
┌─ API 层 (FastAPI，薄) ───────┴──────────────────────────────────────────────────┐
│  api/app.py  create_app() → LibraryContext（库可运行时重新绑定）                │
│  routes.py · library_routes.py · settings_routes.py · cut_routes.py · schemas   │
└──────────────────────────────┬──────────────────────────────────────────────────┘
┌─ 服务 / 编排层 ──────────────┴──────────────────────────────────────────────────┐
│  pipeline/worker.py        WorkerQueue：单个 asyncio worker，任务 + SSE 广播    │
│  pipeline/scanner.py       遍历文件夹、算指纹、去重 → ClipCandidate             │
│  pipeline/orchestrator.py  单片段流水线、重新分析、关键帧、孤儿清理             │
│  pipeline/subtitle_exporter.py   成片重新转写 → iTT / SRT                      │
│  pipeline/cutplan_service.py + cutplan/*   粗剪导演 agent · 剪辑助手           │
└──────────────────────────────┬──────────────────────────────────────────────────┘
                               │ 只依赖 Protocol (ports/*)
┌─ 适配器层 (adapters/*) ──────┴──────────────────────────────────────────────────┐
│  ffprobe/ffmpeg · Pillow(+HEIF) · Silero VAD · Demucs · mlx-whisper ·           │
│  Qwen3-ASR + ForcedAligner (mlx-audio) · OpenAI 兼容 文本/视觉/agent ·          │
│  SQLite（素材目录 + FTS5、粗剪会话）· 文件系统素材库写入                         │
└─────────────────────────────────────────────────────────────────────────────────┘
```

每个外部依赖都定义为 `ports/` 里的一个 `Protocol`。编排器、导演和字幕导出器只依赖这些接口，因此任何适配器都可以替换，各服务也能用 fake（`tests/fakes`）做单元测试。真实适配器只在 `api/app.py::_build_into` 一处组装。完整设计见 [`docs/detailed-design.md`](./docs/detailed-design.md)。

### 源码结构

```
backend/cutfinder/
├── domain/        Pydantic 模型 + 枚举：Clip、ClipSummary、Tag、Segment、Transcript、
│                  AnalysisResult、Job、RollType(A/B/photo)、Source(auto/manual)、ClipStatus…
├── ports/         Protocol 接口：MetadataProbe、ThumbnailMaker、FrameExtractor、SpeechDetector、
│                  Transcriber、VocalSeparator、CueSegmenter、Summarizer、VisionTagger、
│                  LibraryWriter、CatalogRepository；cutplan.py：FootageRetriever、
│                  BrollInspector、LLMAgentClient、CutSessionStore
├── adapters/      各接口的具体实现（见下表）
├── pipeline/      scanner · orchestrator · worker · subtitle_exporter · cutplan_service
├── cutplan/       director（tool loop）· prompts · preflight · request_parse · format
├── subtitle/      纯函数 SRT / iTT (TTML) 渲染
├── api/           FastAPI 应用工厂 + 路由 + 请求/响应 schema
├── config.py      环境变量 + ~/.cutfinder/config.json（全局）+ <library>/.cutfinder/config.json
├── localdate.py   片段"拍摄日"（本地日期）的唯一定义
└── logbuffer.py   内存环形日志缓冲，供 GET /api/logs 使用

macos/CutFinder/
├── App/           CutFinderApp（菜单命令 ⌘1–5、⌘R、⌘F…）、AppState（库、筛选、
│                  选中项、任务轮询）、CutplanModel、AppLanguage（zh/en）、DebugHooks
├── Backend/       BackendManager（子进程引擎生命周期）、Runtime（路径、shell、环境准备）
├── API/           APIClient（REST 调用）、Models（Codable DTO、ISODate.dayKey）
├── Theme/         颜色、卡片与按钮样式
├── Resources/     Localizable.xcstrings（zh/en）、资源、Info.plist、entitlements
└── Views/         Rail · Library（LibraryView、ClipCard、FilterSidebar）· Detail（ClipInspector）
                   · Jobs · Cutplan（CutplanView、CutplanSettingsSheet）· Subtitles · Logs
                   · Settings · Setup（BackendStatusView、LibraryOnboardingView）· Common
```

### 功能 → 模块对照

#### App 外壳与引擎生命周期

| 功能 | 原生 App | 引擎 |
|---|---|---|
| 启动并托管引擎 | `Backend/BackendManager.swift`：从 5080 起找空闲端口，在 Python 看门狗下运行 `uvicorn cutfinder.api.app:app`（`CUTFINDER_PARENT_PID` 退出即自杀），然后轮询健康状态 | `api/app.py::create_app` |
| 首次运行环境准备（发布版 `.app`） | `Backend/Runtime.swift`：把内置 payload 同步到 Application Support，并在补全 PATH 后执行 `uv sync` | — |
| 启动 / 出错界面 | `Views/Setup/BackendStatusView.swift` | — |
| 导航（5 个区域 + 设置） | `Views/Rail/IconRail.swift`、`Views/RootView.swift`、`App/AppState.swift`（`NavTab`） | — |
| 界面语言 zh/en | `App/AppLanguage.swift` + `Resources/Localizable.xcstrings` | `ui_language` 偏好；双语提示词与消息（`cutplan/prompts.py::message`） |
| 实时后端日志 | `Views/Logs/LogsView.swift`（按 `seq` 轮询） | `logbuffer.py` `RingBufferHandler` → `GET /api/logs` |

#### 素材库绑定与配置

| 功能 | 模块 |
|---|---|
| 运行时绑定或切换素材库（无需重启） | `LibraryOnboardingView` / `FilterSidebar` → `POST /api/library`（`api/library_routes.py`）→ `api/app.py::_build_into` 在可变的 `LibraryContext` 中重建 repo、orchestrator、worker 和导演，并把选择保存到 `~/.cutfinder/active_library`。`CUTFINDER_LIBRARY` 可在单次运行中覆盖，且不保存 |
| 设置（AI 服务端、模型、语音引擎、文件夹、开关） | `Views/Settings/SettingsView.swift` → `GET/PUT /api/settings`（`api/settings_routes.py`）→ `config.py`。全机共享的键（`_GLOBAL_KEYS`、`_GLOBAL_PREF_KEYS`：endpoint/key、语音引擎、Whisper/Qwen 模型、人声分离、自动关键帧、界面语言、模型文件夹）写入 `~/.cutfinder/config.json`；其余为每个库独立的 `Prefs`，写入 `<library>/.cutfinder/config.json` |
| "测试连接" | `POST /api/settings/openai/test` → `adapters/openai_check.py::check_openai_compat`（列出模型 id，标出缺失的文本/视觉模型） |
| 模型文件夹 + 下载状态、粘贴 HF 链接 | `GET /api/models/status`；`config.py::models_root`、`normalize_hf_repo` |
| 原生文件夹/文件选择器、打开 / 在 Finder 中显示 | `POST /api/pick-folder`、`/api/pick-file`、`/api/open`（`api/routes.py`） |

#### 扫描与单片段分析（入库流水线）

| 步骤 | 模块 |
|---|---|
| 发起扫描（⌘R） | `AppState` → `POST /api/scan` → `WorkerQueue.enqueue_scan` |
| 遍历源文件夹、跳过隐藏文件、按指纹去重 `sha256(大小 ‖ 前 4 MiB)` | `pipeline/scanner.py::Scanner` + `CatalogRepository.exists_fingerprint` |
| 元数据（时长、分辨率、帧率、音轨、内嵌拍摄时间 → 回退到文件创建时间） | `adapters/ffmpeg_probe.py::FfmpegProbe`（视频）、`adapters/pillow_image.py::PillowImageProbe`（照片，EXIF，HEIC 经 `pillow-heif`） |
| 缩略图 | `adapters/ffmpeg_media.py::FfmpegThumbnailMaker`、`PillowThumbnailMaker`（照片）→ `.cutfinder/thumbnails/` |
| A/B 分类（语音占比 ≥ `vad_threshold`） | `adapters/silero_vad.py::SileroSpeechDetector` |
| A-roll：可选人声分离（`vocal_separation`，默认关） | `adapters/demucs_separator.py::DemucsSeparator`（htdemucs，MPS；失败时回退到原始音频） |
| A-roll：转写（由 `transcription_engine` 决定引擎） | `adapters/mlx_whisper.py::MlxWhisperTranscriber` **或** `adapters/qwen_transcriber.py::QwenTranscriber`：VAD 分块（`qwen_max_chunk_s`）→ Qwen3-ASR → ForcedAligner → 去掉重复循环和未对齐的"堆积" → 分组/合并字幕条 |
| A-roll：中文/英文简介 + 标签 | `adapters/openai_text.py::OpenAITextSummarizer`（提示词在 `text_prompts.py`，宽松 JSON 解析在 `_jsonparse.py`） |
| B-roll：抽帧 + 画面描述 + 标签 | `FfmpegFrameExtractor.extract` → `adapters/openai_vision.py::OpenAIVisionTagger`（base64 帧；提示词在 `vision_prompts.py`） |
| 照片：描述 + 标签 | JPEG 预览图 → `OpenAIVisionTagger`（无转写/关键帧） |
| 写入元数据、分析结果、标签、转写 | `adapters/sqlite_repo.py::SqliteRepository`（`upsert_clip`、`update_analysis`、`save_transcript`） |
| 复制到 `<library>/YYYY-MM-DD/{A-roll,B-roll,photos}/`，命名为 `A-0001.ext` / `B-…` / `photo-…` | `adapters/fs_library.py::FsLibraryWriter.copy_into`（`shutil.copy2`，用 `setattrlist` 恢复创建时间，校验大小）。日期由 `localdate.py::local_day` 计算 |
| 错误隔离（`partial` / `error` 状态，片段仍会归档） | `pipeline/orchestrator.py::Orchestrator.process_clip` 对每一步单独兜底 |
| 进度事件 | `Orchestrator.progress_callback` → `WorkerQueue` → SSE |

#### 浏览、搜索与纠正

| 功能 | 原生 App | 引擎 |
|---|---|---|
| 按本地拍摄日期分组的缩略图墙 | `Views/Library/LibraryView.swift`、`ClipCard.swift`；日期键 `API/Models.swift::ISODate.dayKey`（与 `localdate.py` 一致） | `GET /api/clips`、`GET /api/clips/{id}/thumbnail` |
| 按类型 / 日期 / 标签筛选、排序 | `Views/Library/FilterSidebar.swift`、`AppState.ClipFilter` | `GET /api/clips` → `SqliteRepository.query_clips(ClipFilter)` |
| 全文搜索（文件名、简介、描述、标签、转写） | `SearchField`（⌘F） | `GET /api/search` → FTS5（`SqliteRepository.search`） |
| 检查面板：简介、转写、路径、关键帧 | `Views/Detail/ClipInspector.swift` | `GET /api/clips/{id}` |
| 编辑标签（记为 `Source.MANUAL`，重新分析后仍保留） | `ClipInspector` | `PUT /api/clips/{id}/tags`、`PATCH /api/clips/{id}` |
| 纠正 A/B 判定（移动并重命名副本） | `ClipInspector` | `PATCH /api/clips/{id}/roll` → `correct_roll` + `FsLibraryWriter.recategorize` + `set_library_path` |
| 重新分析单个片段 | `ClipInspector` | `POST /api/clips/{id}/reanalyze` → `Orchestrator.reanalyze` |
| 清理已删除的副本（孤儿条目） | 设置 → 维护 | `GET/POST /api/library/orphans[/delete]` → `Orchestrator.find_orphaned_clips` / `delete_clips`（素材库不可访问时跳过） |

#### 关键帧建议

| 功能 | 模块 |
|---|---|
| 按需或批量 | `POST /api/clips/{id}/keyframes`、`POST /api/keyframes` → `WorkerQueue`（`kind="keyframes"`）→ `Orchestrator.recommend_keyframes` |
| 扫描后自动排队（`keyframe_auto`，默认关） | `WorkerQueue`，在扫描任务完成后触发 |
| A-roll：基于转写选剪辑点 | `OpenAITextSummarizer.recommend_cuts(segments, n)` |
| B-roll：基于抽帧选高光帧 | `OpenAIVisionTagger.recommend_keyframes` |
| 每条建议的代表帧 | `FfmpegFrameExtractor.grab_at` → `.cutfinder/keyframes/`，由 `GET /api/clips/{id}/keyframes/{rank}/image` 提供 |
| 存储 | `SqliteRepository.save_keyframes` / `get_keyframes` / `clip_ids_without_keyframes` |

#### 字幕导出（成片）

| 功能 | 模块 |
|---|---|
| 界面 + 实时进度（切换标签或重启 App 后自动重新接上） | `Views/Subtitles/SubtitlesView.swift`（`SubtitlesModel`）→ `POST /api/subtitles/export`、`GET /api/subtitles/{job_id}`（阶段 + 进度）、`/reveal`、`GET /api/subtitles/model-ready` |
| 任务 | `WorkerQueue`（`kind="subtitle"`，阶段：人声分离 → 转写 → 断句） |
| 重新转写（始终做人声分离） | `pipeline/subtitle_exporter.py::SubtitleExporter` → 当前配置的 `Transcriber` + `DemucsSeparator`。tqdm 进度经 `adapters/_progress.py::patch_tqdm` 转发 |
| AI 断句（Qwen 引擎） | `adapters/llm_segmenter.py::OpenAICueSegmenter` + `adapters/llm_cues.py`（把对齐后的 token 分窗，再把 LLM 返回的 `|` 断点映射回 token 边界） |
| 输出 iTT（FCP 原生 TTML）+ SRT，不覆盖已有文件 | `subtitle/format.py::to_itt` / `to_srt` / `enforce_min_duration`；`_non_overwriting_path` |

#### 封面生成（成片）

选一个成片（只读），主标题/副标题可填可不填，生成 1–10 张拼贴风封面：风景背景、带白描边的人物抠图、三张拍立得小图、倾斜的中文大标题；输出 1280×720 和 2560×1440 的 PNG + JPG（每个都小于 2 MB；2560×1440 是由 1080p 放大的）。没填的标题由文本模型根据视频转写来写。需要 `swiftc`（Xcode Command Line Tools）：Vision 辅助程序首次使用时编译到 `~/Library/Caches/CutFinder/`，最近几次的渲染结果也缓存在那里。

| 功能 | 位置 |
|---|---|
| 界面、进度、预览、导出 | `Views/Covers/CoversView.swift` → `POST /api/covers`、`GET /api/covers/{job_id}`、`/export` |
| 任务 | `WorkerQueue`（`kind="cover"`；阶段：sample → ocr → vision → transcribe → titles → cutout → compose） |
| 编排、帧过滤、导出命名 | `pipeline/cover_generator.py::CoverGenerator`，依赖 `ports/cover.py` |
| OCR 与主体蒙版（macOS Vision） | `adapters/vision_helper.py`、`adapters/swift/cover_vision.swift` |
| 帧评分与标题 / 拼贴版式 | `adapters/openai_cover.py` / `adapters/pillow_cover.py` |

#### 剪辑助手（beta）

| 功能 | 模块 |
|---|---|
| 对话界面、提问卡片、导演笔记、Final Cut Pro 面板 | `Views/Cutplan/CutplanView.swift`、`QuestionCard.swift`、`DirectorNotes.swift`、`ProjectPanel.swift`、`App/CutplanModel.swift` |
| 生成选项 | `Views/Cutplan/CutplanSettingsSheet.swift` → `cut_*` 偏好 |
| 导演提示词（内置：通用部分 + 各视频类型部分，中英文） | `cutplan/prompts.py`（`DIRECTOR_PROMPT_*`、`TYPE_PROMPTS_*`）、`CutDirector._staged_system_prompt` |
| 会话、消息、方案 | `api/cut_routes.py` → `adapters/sqlite_cutplan.py::SqliteCutSessionStore`（`cut_sessions` + 消息 + 方案，级联删除；绑定库时重置中断的会话） |
| 一轮对话（作为后台任务） | `WorkerQueue`（`kind="cutplan"`）→ `pipeline/cutplan_service.py::CutPlanService.handle`（加载历史和已存参数，运行导演，保存消息、方案和标题） |
| 从自由文本中提取日期 / 时长 / 类型 / 画幅 | `cutplan/request_parse.py::parse_request_fields`（纯 Python；追问轮次时合并到已记住的参数上），再由 `cutplan/interpret.py` 用本地模型理解口语说法（代码校验） |
| 先问再剪（日期 / 时长 / 视频类型 / 镜头顺序，一张卡片） | `cutplan/preflight.py::check_preflight` → `PendingClarification`。`CutDirector.resume_day` 从暂停的那一天继续 |
| 按拍摄日逐天生成 | `cutplan/director.py::CutDirector.generate`。`mode="agent"`：每天一个 tool loop（`search_footage`、`get_clip_detail`、`inspect_broll`、`emit_plan`）。失败时回退到 `staged`（每天一次提示，在 token 预算内带完整上下文）。时间线计算、入出点钳制和收尾判断（默认不限轮数，连续几轮没有进展就结束）全部由 Python 完成。每天内的镜头顺序由请求的 `order` 决定：按拍摄时间或按话题 |
| 给 agent 用的素材工具（只读） | `adapters/sqlite_footage.py::CatalogFootageRetriever`、`adapters/broll_inspector.py::CatalogBrollInspector`（实时用 Qwen4 查看 B-roll 画面） |
| 带工具的 LLM 调用 | `adapters/openai_agent.py::OpenAIAgentClient`（`run`、`complete`、`count_tokens`） |
| 追问修改合并进已有方案；可选 critic 复审 | `CutDirector._seed_merged`、`_apply_critic` / `_critique`（`cut_critic_enabled`，默认开） |
| vlog / 口播 / 其他的素材与顺序规则 | `CutDirector._footage`、`director.py::_order` |
| 导演默认值 | 单次模型输出 65536 token（含思考）、素材目录、工具轮数和 B-roll 画面查看不限次数、审片复检开；素材库 `config.json` 里已保存的值优先 |
| Markdown 镜头清单 | `cutplan/format.py::to_shotlist_markdown` |
| 读写 Final Cut Pro 资源库 | `adapters/fcp_library.py`、`cutplan/fcp_timeline.py`、`cutplan/fcp_edit.py`、`pipeline/cut_export.py` |
| 用对话剪辑 | `cutplan/cut_requests.py`（时间、第几段 → 准确位置）、`cutplan/fcp_cut.py`、`pipeline/assist_cuts.py`（确认清单）、`adapters/cut_preview.py`、`Views/Cutplan/EditListCard.swift` |
| 用对话改特效 | `pipeline/assist_service.py`、`cutplan/assist_parse.py`、`adapters/openai_assist.py`（含看图找特效，画面描述在 `effects/catalog.py` 的 `LOOKS`） |
| 助手的记忆 | `adapters/assistant_memory.py`、`cutplan/habits.py`、`api/memory_routes.py`、`Views/Cutplan/MemorySheet.swift` |
| 综艺特效（`cut_effects_enabled`，默认开） | 分镜表完成后由 `pipeline/effects_service.py::EffectsService` 处理：`adapters/openai_effects.py` 按台词和画面挑瞬间，`effects/placement.py` 定位置和密度，`adapters/effect_renderer.py` 渲染透明叠加层到 `<素材库>/<日期>/effects/<片段>/`，`cutplan/fcpxml.py` 写进导出。28 个内置特效在 `effects/catalog.py`；库在 `~/Library/Application Support/CutFinder/effects/library/`，分 `builtin/`（随 App 刷新）和 `custom/`（永不改动）。「特效库」页（⌘7）可单独关掉某个特效，开关存在 `effects/disabled.json`，App 更新不影响 |

#### 任务、队列与进度

| 功能 | 模块 |
|---|---|
| 单个顺序 worker（同一时间只跑一个模型任务） | `pipeline/worker.py::WorkerQueue`：一个 `asyncio.Queue`，条目为 `clip` / `reanalyze` / `keyframes` / `subtitle` / `cutplan`；阻塞工作放到事件循环之外执行 |
| 任务记录、失败项、重试 | `SqliteRepository` 任务表（`create_job`、`update_job`、`record_failed_item`）；`POST /api/jobs/{id}/retry` 重新排队失败项 |
| 暂停 / 恢复 / 删除；重启后续跑 | `POST /api/jobs/pause`、`/resume`、`/{id}/resume`，`DELETE /api/jobs/{id}`；绑定库时 `reset_interrupted_jobs` 把未完成的任务标为 `paused` |
| 实时进度 | `GET /api/jobs/{id}/events`（经 `_EventStream` 的 SSE）+ `AppState` 轮询；`Views/Jobs/JobsView.swift`、素材库下方的 `ActivityStrip`、导航栏上的活动圆点 |
| 释放空闲的语音模型 | `api/app.py` 中的 `_release_idle_models`（`MlxWhisperTranscriber.unload_cache`、`QwenTranscriber.unload_cache`、`DemucsSeparator.unload`） |

### 存储结构

```
~/.cutfinder/
├── config.json              全局：endpoint/key、模型名、语音引擎、界面语言…
└── active_library           上次绑定的素材库路径
<library>/
├── YYYY-MM-DD/A-roll/A-0001.mov  ·  B-roll/B-0001.mp4  ·  photos/photo-0001.heic
└── .cutfinder/
    ├── config.json          每个库独立的 Prefs（源文件夹、阈值、抽帧数、cut_* …）
    ├── catalog.sqlite       片段 · 标签 · 转写 · 关键帧 · 任务 · FTS5 · 粗剪会话（WAL）
    ├── thumbnails/          每个片段一张 JPEG
    └── keyframes/           每条关键帧建议的代表帧
<repo>/models/（或 models_dir）  whisper/ · qwen/ · demucs/ 权重，首次使用时下载
```

### 模型服务

| 用途                     | 模型                                                        | 运行方式                    |
| ------------------------ | ---------------------------------------------------------- | --------------------------- |
| A-roll 简介/标签（文本） | `Qwen4-35B-A3B`                                          | 本地 OpenAI 兼容服务端（`/chat/completions`）|
| B-roll 画面识别（视觉）  | `Qwen4-35B-A3B`                                          | 同一服务端，base64 传帧 |
| 照片描述 + 标签（视觉）  | `Qwen4-35B-A3B`                                          | 同一服务端，照片的 JPEG 预览以 base64 传入 |
| A-roll 语音转写          | **语音引擎，「设置」里可选：** `mlx-whisper`（默认 `mlx-community/whisper-large-v3-mlx`）**或** Qwen3-ASR + ForcedAligner（`mlx-community/Qwen3-ASR-1.7B-8bit` + `Qwen3-ForcedAligner-0.6B-8bit`） | 独立本地进程（服务端不托管音频） |
| A/B 人声检测             | Silero VAD                                                 | 本地                        |

文本与视觉由**本地 OpenAI 兼容服务端**托管——任何暴露标准 `/chat/completions` 接口的服务端都可用。[OMLX](https://github.com/jundot/omlx) 是本项目开发时依据的参考实现（Apple Silicon 本地推理服务器，菜单栏 App）；LM Studio、Ollama 的 OpenAI 兼容接口、vLLM 同样可用。**现在一个多模态模型同时服务文本与视觉——默认 `Qwen4-35B-A3B`**；`text_model` / `vision_model` 两个设置项仍各自保留（默认同一个模型），需要时也可分别指向不同模型。服务端负责加载/卸载与内存管理（LRU 淘汰、pin、按模型 TTL）。

**语音引擎（设置 → 语音引擎）。** 一个选项决定**所有** A-roll 语音处理 —— 编目转写、关键帧推理、字幕导出：

- **Whisper** —— `mlx-whisper` large-v3，英文较稳。
- **Qwen3-ASR + ForcedAligner**（中文 / 中英混合推荐）—— Qwen3-ASR 的中文文本远比 whisper 准确，ForcedAligner 给出真实的逐字时间戳，因此长片段的字幕也不会像 whisper 那样越到后面越漂移。音频先按静音（Silero VAD）切成片段（默认 60 秒，上限 300 秒 —— 对齐器单段只能标注约 400 秒内的时间戳），所以能处理任意长度的视频。两个模型都通过 `mlx-audio` 本地运行（OpenAI 兼容服务端无法经 HTTP 托管对齐器——`/audio/transcriptions` 没有 text 参数）。

> ⚠️ 模型名必须与你服务端实际加载的 id 完全一致。默认文本/视觉模型为 `Qwen4-35B-A3B`；如你的服务端暴露的是带后缀的 id，请在「设置」页或 `<库>/.cutfinder/config.json` 里改 `text_model` / `vision_model`。

---

## 要求 (Requirements)

### 必需

| 依赖                                                 | 说明                                                                                                           |
| ---------------------------------------------------- | -------------------------------------------------------------------------------------------------------------- |
| **macOS + Apple Silicon**                            | AI 推理依赖 Metal GPU，无法在 Docker / x86_macOS 上运行                                                        |
| 本地 **OpenAI 兼容模型服务器**                        | 暴露 `/chat/completions` 接口；[OMLX](https://github.com/jundot/omlx) ≥ 0.1 是参考实现（Apple Silicon 菜单栏 App），LM Studio / Ollama / vLLM 同样可用，需预加载 `Qwen4-35B-A3B`（一个多模态模型，文本+视觉共用） |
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

- 真实集成测试中**视觉/文本打标的输出文本可能中英混杂**（Qwen4-35B-A3B 的模型/prompt 表现，非适配器 bug）；结构化结果（description/summary + tags）始终有效。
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
