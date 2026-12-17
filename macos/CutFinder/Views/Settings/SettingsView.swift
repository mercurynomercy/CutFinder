import SwiftUI

/// ⌘, window. Per-library prefs + machine-global keys share one GET/PUT /api/settings.
struct SettingsView: View {
    @Environment(AppState.self) private var app

    @State private var prefs: Prefs?
    @State private var saved: Prefs?
    @State private var apiKeyInput = ""
    @State private var loadError: String?
    @State private var saving = false
    @State private var testState: TestState = .idle
    @State private var newExt = ""
    @State private var newPhotoExt = ""
    @State private var pendingLibrary: String?
    @State private var orphanIDs: [Int] = []
    @State private var uiLanguage = AppLanguage.current
    @State private var modelsStatus: ModelsStatus?
    private let launchLanguage = AppLanguage.current

    enum TestState: Equatable { case idle, testing, ok(Int, [String]), failed(String) }

    var body: some View {
        Group {
            if !app.backend.status.isReady {
                EmptyStateView(icon: "cpu", title: String(localized: "本地服务未就绪"), detail: String(localized: "服务启动后才能修改设置。"))
            } else if app.libraryPath == "" {
                EmptyStateView(icon: "folder.badge.plus", title: String(localized: "请先选择素材库"), detail: String(localized: "设置按素材库保存。"))
                    .overlay(alignment: .bottom) { Button("选择文件夹…") { app.chooseLibrary() }.buttonStyle(.primary).padding(30) }
            } else if let loadError {
                EmptyStateView(icon: "exclamationmark.triangle", title: String(localized: "无法读取设置"), detail: loadError)
            } else if prefs != nil {
                form
            } else {
                ProgressView()
            }
        }
        .frame(width: 620, height: 680)
        .task(id: app.libraryPath) { await load() }
        .task(id: statusKey) {
            try? await Task.sleep(for: .milliseconds(400))  // debounce typing
            await refreshModelsStatus()
        }
        .confirmationDialog("切换素材库？", isPresented: Binding(get: { pendingLibrary != nil }, set: { if !$0 { pendingLibrary = nil } })) {
            Button("切换") { if let p = pendingLibrary { Task { await app.bindLibrary(p) } } }
            Button("取消", role: .cancel) {}
        } message: {
            Text("切换到 \(pendingLibrary ?? "")。原素材库的数据不会被删除，可随时切回。")
        }
        .confirmationDialog("清理已删除的素材？", isPresented: Binding(get: { !orphanIDs.isEmpty }, set: { if !$0 { orphanIDs = [] } })) {
            Button("从目录中移除 \(orphanIDs.count) 条", role: .destructive) { deleteOrphans() }
            Button("取消", role: .cancel) {}
        } message: {
            Text("这些素材在素材库中的副本已被删除。只会移除目录记录、缩略图和关键帧，原始文件不受影响。")
        }
    }

    private var form: some View {
        let p = Binding(get: { prefs ?? Prefs() }, set: { prefs = $0 })
        return VStack(spacing: 0) {
            Form {
                Section("素材") {
                    LabeledContent("素材库") {
                        HStack {
                            Text(app.libraryPath ?? "").lineLimit(1).truncationMode(.middle).foregroundStyle(Theme.text2)
                            Button("更改…") {
                                if let u = Panels.chooseDirectory(title: String(localized: "选择素材库文件夹")), u.path != app.libraryPath { pendingLibrary = u.path }
                            }
                        }
                    }
                    VStack(alignment: .leading, spacing: 6) {
                        Text("源文件夹（只读扫描，不会修改原始文件）")
                        ForEach(p.wrappedValue.source_folders, id: \.self) { f in
                            HStack {
                                Image(systemName: "folder").foregroundStyle(Theme.text3)
                                Text(f).font(.system(size: 12)).lineLimit(1).truncationMode(.middle)
                                Spacer()
                                Button { p.wrappedValue.source_folders.removeAll { $0 == f } } label: { Image(systemName: "minus.circle") }
                                    .buttonStyle(.plain).foregroundStyle(Theme.text3).help("移除")
                            }
                        }
                        Button("添加文件夹…") {
                            if let u = Panels.chooseDirectory(title: String(localized: "添加源文件夹")), !p.wrappedValue.source_folders.contains(u.path) {
                                p.wrappedValue.source_folders.append(u.path)
                            }
                        }
                    }
                    extensionEditor(String(localized: "视频扩展名"), list: p.extensions, input: $newExt, placeholder: ".webm")
                    extensionEditor(String(localized: "照片扩展名"), list: p.photo_extensions, input: $newPhotoExt, placeholder: ".webp")
                }

                Section {
                    TextField("Base URL", text: p.OPENAI_BASE_URL, prompt: Text("http://localhost:8000/v1"))
                    SecureField("API 密钥", text: $apiKeyInput,
                                prompt: Text(p.wrappedValue.OPENAI_API_KEY.isEmpty ? "sk-…" : "已配置（留空则保持不变）"))
                    TextField("文本模型（A-roll 简介）", text: p.TEXT_MODEL, prompt: Text("Qwen4-35B-A3B"))
                    TextField("视觉模型（B-roll 打标）", text: p.VISION_MODEL, prompt: Text("Qwen4-35B-A3B"))
                    Picker("推理强度", selection: p.reasoning_effort) {
                        Text("默认").tag("")
                        Text(verbatim: "low").tag("low")
                        Text(verbatim: "medium").tag("medium")
                        Text(verbatim: "high").tag("high")
                    }
                    HStack {
                        testResult
                        Spacer()
                        Button(testState == .testing ? "测试中…" : "测试连接") { testConnection() }
                            .disabled(testState == .testing)
                    }
                } header: {
                    Text("AI 模型服务")
                } footer: {
                    Text("本机的 OpenAI 兼容服务（OMLX、LM Studio、Ollama 等）。所有素材库共用这组设置。").font(Theme.caption)
                }

                Section("语音识别（A-roll）") {
                    Picker("引擎", selection: p.transcription_engine) {
                        Text("Whisper（mlx-whisper）").tag("whisper")
                        Text("Qwen3-ASR + 强制对齐").tag("qwen")
                    }
                    if p.wrappedValue.transcription_engine == "qwen" {
                        modelField("ASR 模型", text: p.qwen_asr_model, key: "qwen_asr")
                        modelField("对齐模型", text: p.qwen_aligner_model, key: "qwen_aligner")
                        Stepper(value: p.qwen_max_chunk_s, in: 5...300, step: 5) {
                            LabeledContent("单段最长（秒）", value: String(Int(p.wrappedValue.qwen_max_chunk_s)))
                        }
                    } else {
                        modelField("Whisper 模型", text: p.whisper_model, key: "whisper")
                    }
                    Toggle("转写前分离人声（Demucs）", isOn: p.vocal_separation)
                    LabeledContent("语音检测阈值（VAD）") {
                        HStack {
                            // No `step:` — on macOS it draws a tick mark per step; round to 0.01 instead.
                            Slider(value: Binding(get: { p.wrappedValue.vad_threshold },
                                                  set: { p.wrappedValue.vad_threshold = ($0 * 100).rounded() / 100 }),
                                   in: 0.05...1).frame(width: 180)
                            Text(String(format: "%.2f", p.wrappedValue.vad_threshold)).font(Theme.mono(12)).frame(width: 36)
                        }
                    }
                }

                Section {
                    modelsDirRow(p.models_dir)
                } header: {
                    Text("模型存储")
                } footer: {
                    Text("语音识别与人声分离模型下载到这里，之后离线复用。更换目录不会移动已下载的模型。").font(Theme.caption)
                }

                Section("分析") {
                    Picker("AI 输出语言", selection: p.output_language) {
                        Text("中文").tag("zh")
                        Text("English").tag("en")
                    }
                    Stepper(value: p.broll_frame_count, in: 1...20) {
                        LabeledContent("B-roll 抽帧数", value: "\(p.wrappedValue.broll_frame_count)")
                    }
                    Stepper(value: p.keyframe_count, in: 1...10) {
                        LabeledContent("每条素材的剪辑点建议数", value: "\(p.wrappedValue.keyframe_count)")
                    }
                    Toggle("扫描后自动生成剪辑点建议", isOn: p.keyframe_auto)
                }

                Section {
                    Picker("界面语言", selection: $uiLanguage) {
                        Text("跟随系统").tag(AppLanguage.system)
                        Text("中文").tag(AppLanguage.zh)
                        Text("English").tag(AppLanguage.en)
                    }
                    .onChange(of: uiLanguage) { AppLanguage.set(uiLanguage) }
                    if uiLanguage != launchLanguage {
                        HStack {
                            Text("重新启动 CutFinder 后生效。").font(Theme.caption).foregroundStyle(Theme.text2)
                            Spacer()
                            Button("立即重启") { AppLanguage.relaunch() }
                        }
                    }
                } header: {
                    Text("界面")
                } footer: {
                    Text("与「AI 输出语言」无关：后者决定简介、标签和字幕的语言。").font(Theme.caption)
                }

                Section("维护") {
                    HStack {
                        Button("为所有素材生成剪辑点建议") { app.suggestAllKeyframes() }
                        Button("清理已删除的素材…") { checkOrphans() }
                        Spacer()
                        Button("查看日志") { app.tab = .logs }
                    }
                }
            }
            .formStyle(.grouped)

            HStack {
                if dirty { Text("有未保存的更改").font(Theme.caption).foregroundStyle(Theme.warning) }
                Spacer()
                Button("还原") { prefs = saved; apiKeyInput = "" }.disabled(!dirty)
                Button(saving ? "保存中…" : "保存") { save() }
                    .buttonStyle(.primary)
                    .keyboardShortcut("s", modifiers: .command)
                    .disabled(saving || !dirty)
            }
            .padding(.horizontal, 20).frame(height: 56)
            .overlay(alignment: .top) { Rectangle().fill(Theme.divider).frame(height: 1) }
        }
    }

    private var dirty: Bool { prefs != saved || !apiKeyInput.isEmpty }

    @ViewBuilder private var testResult: some View {
        switch testState {
        case .idle, .testing: EmptyView()
        case .ok(let n, let missing):
            if missing.isEmpty {
                Label("连接成功，共 \(n) 个模型", systemImage: "checkmark.circle.fill").foregroundStyle(Theme.success)
            } else {
                Label("已连接，但缺少：\(missing.joined(separator: "、"))", systemImage: "exclamationmark.triangle.fill")
                    .foregroundStyle(Theme.warning)
            }
        case .failed(let m):
            Label(m, systemImage: "xmark.octagon.fill").foregroundStyle(Theme.error).lineLimit(2)
        }
    }

    // MARK: Model storage

    private var statusKey: [String] {
        guard let p = prefs else { return [] }
        return [p.models_dir, p.whisper_model, p.qwen_asr_model, p.qwen_aligner_model]
    }

    private func refreshModelsStatus() async {
        guard let p = prefs else { return }
        modelsStatus = try? await app.api.modelsStatus(dir: p.models_dir, whisper: p.whisper_model,
                                                       qwenASR: p.qwen_asr_model, qwenAligner: p.qwen_aligner_model)
    }

    private static func gb(_ bytes: Int64) -> String { String(format: "%.2f GB", Double(bytes) / 1_000_000_000) }

    /// IndexVoice-style folder row: path + 选择… + reveal in Finder, free space on the right.
    private func modelsDirRow(_ dir: Binding<String>) -> some View {
        let shown = modelsStatus?.dir ?? dir.wrappedValue
        return VStack(alignment: .leading, spacing: 8) {
            HStack {
                Text("模型目录")
                Spacer()
                if let s = modelsStatus { Text("可用 \(Self.gb(s.free_bytes))").font(Theme.caption).foregroundStyle(Theme.text3) }
            }
            HStack(spacing: 8) {
                Text(shown.isEmpty ? String(localized: "使用默认位置") : (shown as NSString).abbreviatingWithTildeInPath)
                    .font(Theme.mono(12)).lineLimit(1).truncationMode(.middle)
                    .frame(maxWidth: .infinity, alignment: .leading)
                    .padding(.horizontal, 10).padding(.vertical, 6)
                    .background(RoundedRectangle(cornerRadius: 6).fill(Theme.text3.opacity(0.08)))
                Button("选择…") {
                    if let u = Panels.chooseDirectory(title: String(localized: "选择模型目录"),
                                                     start: shown.isEmpty ? nil : URL(fileURLWithPath: shown)) {
                        dir.wrappedValue = u.path
                    }
                }
                Button { NSWorkspace.shared.open(URL(fileURLWithPath: shown)) } label: { Image(systemName: "arrow.up.forward.square") }
                    .help("在访达中打开").disabled(!(modelsStatus?.exists ?? false))
            }
            if !dir.wrappedValue.isEmpty {
                HStack {
                    Spacer()
                    Button("恢复默认位置") { dir.wrappedValue = "" }.buttonStyle(.link).font(Theme.caption)
                }
            }
        }
    }

    /// Model id field that also accepts a pasted Hugging Face link, with download state below.
    private func modelField(_ title: LocalizedStringKey, text: Binding<String>, key: String) -> some View {
        VStack(alignment: .leading, spacing: 4) {
            TextField(title, text: Binding(get: { text.wrappedValue }, set: { text.wrappedValue = Self.hfRepo($0) }),
                      prompt: Text("粘贴 Hugging Face 链接，或 org/name"))
            HStack(spacing: 6) {
                Spacer()
                if let e = modelsStatus?.models[key] {
                    if e.ready {
                        Label(e.local ? "本地目录（\(Self.gb(e.size_bytes))）" : "已下载（\(Self.gb(e.size_bytes))）",
                              systemImage: "checkmark").foregroundStyle(Theme.success)
                    } else if e.local {
                        EmptyView()
                    } else {
                        Label("未下载，首次使用时自动下载", systemImage: "arrow.down.circle").foregroundStyle(Theme.text3)
                    }
                    if let u = e.url.flatMap(URL.init(string:)) {
                        Link(destination: u) { Image(systemName: "link") }.help(u.absoluteString)
                    }
                }
            }
            .font(Theme.caption)
        }
    }

    /// `https://huggingface.co/org/name/tree/main` → `org/name` (backend normalizes too).
    static func hfRepo(_ s: String) -> String {
        guard let u = URL(string: s.trimmingCharacters(in: .whitespaces)),
              let host = u.host, ["huggingface.co", "www.huggingface.co", "hf.co"].contains(host) else { return s }
        let parts = u.path.split(separator: "/")
        return parts.count >= 2 ? "\(parts[0])/\(parts[1])" : s
    }

    private func extensionEditor(_ title: String, list: Binding<[String]>, input: Binding<String>, placeholder: String) -> some View {
        VStack(alignment: .leading, spacing: 6) {
            Text(title)
            FlowLayout(spacing: 5) {
                ForEach(list.wrappedValue, id: \.self) { e in
                    TagChip(name: e) { list.wrappedValue.removeAll { $0 == e } }
                }
            }
            HStack(spacing: 6) {
                TextField("新扩展名", text: input, prompt: Text(placeholder))
                    .labelsHidden().textFieldStyle(.roundedBorder).frame(width: 120)
                    .onSubmit { addExt(list, input) }
                Button("添加") { addExt(list, input) }
                Spacer()
            }
        }
    }

    private func addExt(_ list: Binding<[String]>, _ input: Binding<String>) {
        var e = input.wrappedValue.trimmingCharacters(in: .whitespaces).lowercased()
        input.wrappedValue = ""
        guard !e.isEmpty else { return }
        if !e.hasPrefix(".") { e = "." + e }
        if !list.wrappedValue.contains(e) { list.wrappedValue.append(e) }
    }

    // MARK: IO

    private func load() async {
        guard app.backend.status.isReady, let lib = app.libraryPath, !lib.isEmpty else { return }
        do {
            let p = try await app.api.settings().prefs
            prefs = p; saved = p; apiKeyInput = ""; loadError = nil
        } catch { loadError = error.localizedDescription }
    }

    private func body(of p: Prefs, includeKey: Bool) -> [String: Any] {
        var b: [String: Any] = [
            "source_folders": p.source_folders,
            "extensions": p.extensions,
            "photo_extensions": p.photo_extensions,
            "whisper_model": p.whisper_model,
            "transcription_engine": p.transcription_engine,
            "qwen_asr_model": p.qwen_asr_model,
            "qwen_aligner_model": p.qwen_aligner_model,
            "qwen_max_chunk_s": p.qwen_max_chunk_s,
            "broll_frame_count": p.broll_frame_count,
            "vad_threshold": p.vad_threshold,
            "output_language": p.output_language,
            "keyframe_count": p.keyframe_count,
            "keyframe_auto": p.keyframe_auto,
            "vocal_separation": p.vocal_separation,
            "models_dir": p.models_dir,
            "ui_language": AppLanguage.backendCode,
            "reasoning_effort": p.reasoning_effort,
            "OPENAI_BASE_URL": p.OPENAI_BASE_URL.trimmingCharacters(in: .whitespaces),
            "TEXT_MODEL": p.TEXT_MODEL.trimmingCharacters(in: .whitespaces),
            "VISION_MODEL": p.VISION_MODEL.trimmingCharacters(in: .whitespaces),
        ]
        let key = apiKeyInput.trimmingCharacters(in: .whitespaces)
        if includeKey, !key.isEmpty { b["OPENAI_API_KEY"] = key }
        return b
    }

    private func save() {
        guard let p = prefs else { return }
        saving = true
        Task {
            defer { saving = false }
            do {
                try await app.api.putSettings(body(of: p, includeKey: true))
                await load()
                app.notify(.success, String(localized: "设置已保存"))
            } catch { app.report(error, String(localized: "保存设置失败")) }
        }
    }

    private func testConnection() {
        guard let p = prefs else { return }
        testState = .testing
        Task {
            do {
                let r = try await app.api.testConnection(body(of: p, includeKey: true))
                testState = r.ok ? .ok(r.models?.count ?? 0, r.missing ?? []) : .failed(r.error ?? String(localized: "连接失败"))
            } catch { testState = .failed(error.localizedDescription) }
        }
    }

    private func checkOrphans() {
        Task {
            do {
                let r = try await app.api.orphans()
                if !r.library_reachable { app.notify(.warning, String(localized: "素材库当前无法访问"), String(localized: "外接硬盘是否已连接？为避免误删，暂不清理。")); return }
                if r.orphans.isEmpty { app.notify(.info, String(localized: "没有需要清理的素材")); return }
                orphanIDs = r.orphans.map(\.id)
            } catch { app.report(error) }
        }
    }

    private func deleteOrphans() {
        let ids = orphanIDs
        Task {
            do {
                let r = try await app.api.deleteOrphans(ids)
                app.notify(.success, String(localized: "已清理 \(r.deleted) 条记录"))
                await app.refreshClips()
            } catch { app.report(error) }
        }
    }
}
