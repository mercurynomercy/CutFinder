import AppKit
import Observation
import SwiftUI
import UniformTypeIdentifiers

/// Cover generator state. Lives on AppState so a running job keeps polling
/// while the user is on another tab.
@MainActor @Observable
final class CoversModel {
    enum Phase { case idle, running, done, error }

    /// Preview shapes; `size` is the rendered file each one shows.
    enum Shape: String, CaseIterable, Identifiable {
        case landscape, classic, portrait
        var id: Self { self }
        var label: String {
            switch self {
            case .landscape: String(localized: "YouTube / B站 16:9")
            case .classic: String(localized: "B站首页 4:3")
            case .portrait: String(localized: "小红书 3:4")
            }
        }
        var size: String {
            switch self {
            case .landscape: "1280x720"
            case .classic: "1440x1080"
            case .portrait: "1242x1660"
            }
        }
        var ratio: CGFloat {
            switch self {
            case .landscape: 16.0 / 9.0
            case .classic: 4.0 / 3.0
            case .portrait: 1242.0 / 1660.0
            }
        }
    }

    enum Platform: String, CaseIterable, Identifiable {
        case youtube, bilibili, xiaohongshu
        var id: Self { self }
        var label: String {
            switch self {
            case .youtube: "YouTube"
            case .bilibili: String(localized: "B站")
            case .xiaohongshu: String(localized: "小红书")
            }
        }
    }

    static let maxCount = 10

    var videoPath: String?
    var count = 3 {
        didSet {
            let c = min(Self.maxCount, max(1, count))
            if c != count { count = c }
        }
    }
    var title = ""
    var subtitle = ""
    var titleTokens = 2000 {
        didSet {
            let t = min(4000, max(200, titleTokens))
            if t != titleTokens { titleTokens = t }
        }
    }
    var phase: Phase = .idle
    var progress: Double = 0
    var stage: String?
    var errorText: String?
    var jobID: Int?
    var covers: [CoverItem] = []
    var sourceHeight = 0
    var reused = false
    var shape = Shape.landscape
    var platforms = Set(Platform.allCases)
    var exported: [String] = []

    var canGenerate: Bool { videoPath != nil && phase != .running }

    var phaseText: String {
        switch stage {
        case "sample": String(localized: "抽帧中…")
        case "ocr": String(localized: "过滤带字幕和日期的画面…")
        case "vision": String(localized: "AI 选图中…")
        case "transcribe": String(localized: "转写语音（用于起标题）…")
        case "titles": String(localized: "AI 起标题中…")
        case "cutout": String(localized: "抠图中…")
        case "compose": String(localized: "合成封面中…")
        default: String(localized: "排队中…")
        }
    }

    /// `fresh` redoes the whole analysis; otherwise a video seen before only gets new picks and titles.
    func generate(_ api: APIClient, fresh: Bool = false) async {
        guard canGenerate, let videoPath else { return }
        phase = .running; progress = 0; stage = nil; errorText = nil; covers = []; exported = []; jobID = nil
        do {
            let ref = try await api.generateCovers(video: videoPath, count: count, title: title, subtitle: subtitle, titleTokens: titleTokens, fresh: fresh)
            jobID = ref.job_id
            await follow(ref.job_id, api)
        } catch {
            fail(error.localizedDescription)
        }
    }

    private func follow(_ id: Int, _ api: APIClient) async {
        while true {
            try? await Task.sleep(for: .seconds(1))
            do {
                let j = try await api.job(id)
                progress = j.progress
                stage = j.stage
                guard j.isTerminal else { continue }
                if j.status == "done", let r = try? await api.coverResult(id), !r.covers.isEmpty {
                    covers = r.covers; sourceHeight = r.source_height; reused = r.reused; phase = .done
                } else {
                    fail(j.error ?? (j.status == "cancelled" ? String(localized: "任务已取消") : nil))
                }
                return
            } catch let e as APIError where e.status == 404 {
                fail(String(localized: "任务已被删除")); return
            } catch { continue } // transient
        }
    }

    private func fail(_ message: String?) {
        errorText = message
        phase = .error
    }

    /// Ask for a folder, then write the chosen covers there (nil = all of them).
    func export(_ api: APIClient, indexes: [Int]?) async {
        let start = videoPath.map { URL(fileURLWithPath: $0).deletingLastPathComponent() }
        guard let dir = Panels.chooseDirectory(title: String(localized: "选择封面导出文件夹"), start: start) else { return }
        await export(api, to: dir.path, indexes: indexes)
    }

    func export(_ api: APIClient, to dir: String, indexes: [Int]?) async {
        guard let jobID, !platforms.isEmpty else { return }
        do {
            exported = try await api.exportCovers(jobID, outDir: dir, indexes: indexes,
                                                  platforms: platforms.map(\.rawValue).sorted())
            errorText = nil
        } catch let e as APIError where e.status == 404 || e.status == 410 {
            errorText = String(localized: "这批封面已失效（服务重启或缓存已清理），请重新生成。")
        } catch {
            errorText = error.localizedDescription
        }
    }
}

struct CoversView: View {
    @Environment(AppState.self) private var app
    @State private var preview: CoverItem?

    var body: some View {
        @Bindable var m = app.covers
        VStack(spacing: 0) {
            HStack {
                Text("封面生成").font(Theme.title).foregroundStyle(Theme.text)
                Spacer()
            }
            .padding(.horizontal, 24).frame(height: 56)
            Rectangle().fill(Theme.divider).frame(height: 1)
            ScrollView {
                VStack(alignment: .leading, spacing: 16) {
                    Text("选择剪好的成片，CutFinder 会在本地抽帧、挑图、抠图，并为 YouTube、B站、小红书各排一版封面（PNG + JPG）。原视频只读，不会被修改。")
                        .font(Theme.body).foregroundStyle(Theme.text2)
                        .fixedSize(horizontal: false, vertical: true)
                    videoCard(m)
                    optionsCard(m)
                    status(m)
                    if m.phase == .done { results(m) }
                }
                .frame(maxWidth: 760, alignment: .leading)
                .padding(24)
                .frame(maxWidth: .infinity)
            }
            Rectangle().fill(Theme.divider).frame(height: 1)
            footer(m)
        }
        .background(Theme.mainBG)
        .sheet(item: $preview) { item in
            VStack(alignment: .trailing, spacing: 12) {
                LocalImage(path: path(item, m.shape), contentMode: .fit)
                    .frame(width: m.shape == .portrait ? 449 : m.shape == .classic ? 800 : 960,
                           height: m.shape == .landscape ? 540 : 600)
                Button("关闭") { preview = nil }.buttonStyle(.ghost).keyboardShortcut(.cancelAction)
            }
            .padding(16)
        }
    }

    private func videoCard(_ m: CoversModel) -> some View {
        card {
            HStack(spacing: 12) {
                Image(systemName: "film").font(.system(size: 18))
                    .foregroundStyle(m.videoPath == nil ? Theme.text3 : Theme.accent).frame(width: 28)
                VStack(alignment: .leading, spacing: 2) {
                    Text("视频").font(.system(size: 13, weight: .medium)).foregroundStyle(Theme.text)
                    Text(m.videoPath.map { URL(fileURLWithPath: $0).lastPathComponent } ?? String(localized: "还没有选择视频"))
                        .font(Theme.caption).foregroundStyle(m.videoPath == nil ? Theme.text3 : Theme.text2)
                        .lineLimit(1).truncationMode(.middle)
                        .help(m.videoPath ?? "")
                }
                Spacer()
                Button(m.videoPath == nil ? String(localized: "选择视频…") : String(localized: "更换…")) {
                    if let p = chooseVideo() { m.videoPath = p }
                }
                .buttonStyle(.ghost)
            }
        }
        .disabled(m.phase == .running)
    }

    private func optionsCard(_ m: CoversModel) -> some View {
        @Bindable var m = m
        return card {
            VStack(alignment: .leading, spacing: 10) {
                SectionTitle(title: String(localized: "封面设置"), icon: "slider.horizontal.3")
                HStack(spacing: 8) {
                    Text("生成数量").font(Theme.body).frame(width: 70, alignment: .leading)
                    TextField("", value: $m.count, format: .number)
                        .textFieldStyle(.roundedBorder).frame(width: 56).labelsHidden()
                    Stepper("", value: $m.count, in: 1...CoversModel.maxCount).labelsHidden()
                    Text("1–\(CoversModel.maxCount) 张").font(Theme.caption).foregroundStyle(Theme.text3)
                }
                HStack(spacing: 8) {
                    Text("主标题").font(Theme.body).frame(width: 70, alignment: .leading)
                    TextField("可不填", text: $m.title).textFieldStyle(.roundedBorder)
                }
                HStack(spacing: 8) {
                    Text("副标题").font(Theme.body).frame(width: 70, alignment: .leading)
                    TextField("可不填，例如：轮渡&看海步道&部队火锅", text: $m.subtitle).textFieldStyle(.roundedBorder)
                }
                HStack(spacing: 8) {
                    Text("标题 token").font(Theme.body).frame(width: 70, alignment: .leading)
                    TextField("", value: $m.titleTokens, format: .number)
                        .textFieldStyle(.roundedBorder).frame(width: 72).labelsHidden()
                    Stepper("", value: $m.titleTokens, in: 200...4000, step: 100).labelsHidden()
                    Text("每张封面，默认 2000；标题总是生成失败时调大").font(Theme.caption).foregroundStyle(Theme.text3)
                }
                Text("没填的标题由 AI 根据视频语音来写（需要先转写，长视频要多等几分钟）；填了的原样使用。")
                    .font(Theme.caption).foregroundStyle(Theme.text3)
                    .fixedSize(horizontal: false, vertical: true)
            }
        }
        .disabled(m.phase == .running)
    }

    @ViewBuilder private func status(_ m: CoversModel) -> some View {
        if m.phase == .error {
            Label(m.errorText.map { String(localized: "生成失败：\($0)。可在「后端日志」查看详情。") }
                      ?? String(localized: "生成失败。可在「后端日志」查看详情。"),
                  systemImage: "exclamationmark.triangle.fill")
                .font(Theme.body).foregroundStyle(Theme.error).textSelection(.enabled)
        } else if let e = m.errorText {
            Label(e, systemImage: "exclamationmark.triangle.fill").font(Theme.body).foregroundStyle(Theme.error)
        }
        if !m.exported.isEmpty {
            HStack {
                Label("已导出 \(m.exported.count) 个文件", systemImage: "checkmark.circle.fill")
                    .font(.system(size: 13, weight: .semibold)).foregroundStyle(Theme.success)
                Button("在 Finder 中显示") {
                    NSWorkspace.shared.activateFileViewerSelecting(m.exported.map { URL(fileURLWithPath: $0) })
                }
                .buttonStyle(.ghost)
            }
        }
    }

    private func path(_ item: CoverItem, _ shape: CoversModel.Shape) -> String {
        item.files["\(shape.size).jpg"] ?? item.preview_path
    }

    private func results(_ m: CoversModel) -> some View {
        @Bindable var m = m
        return VStack(alignment: .leading, spacing: 12) {
            HStack {
                SectionTitle(title: String(localized: "生成结果"), icon: "photo")
                Spacer()
                Button("全部导出…") { Task { await m.export(app.api, indexes: nil) } }
                    .buttonStyle(.ghost).disabled(m.platforms.isEmpty)
            }
            Picker("预览尺寸", selection: $m.shape) {
                ForEach(CoversModel.Shape.allCases) { Text($0.label).tag($0) }
            }
            .pickerStyle(.segmented).labelsHidden()
            HStack(spacing: 12) {
                Text("导出平台").font(Theme.body)
                ForEach(CoversModel.Platform.allCases) { platform in
                    Toggle(platform.label, isOn: Binding(
                        get: { m.platforms.contains(platform) },
                        set: { on in
                            if on { m.platforms.insert(platform) } else { m.platforms.remove(platform) }
                        }))
                }
            }
            if m.reused {
                Label("复用了上次的画面分析，只换了选图和标题。一直不满意可以点「完全重跑」。", systemImage: "bolt.fill")
                    .font(Theme.caption).foregroundStyle(Theme.text3)
            }
            if m.sourceHeight > 0 && m.sourceHeight < 1440 {
                Label("2560×1440 由 \(String(m.sourceHeight))p 画面放大得到，清晰度有限。", systemImage: "info.circle")
                    .font(Theme.caption).foregroundStyle(Theme.warning)
            }
            LazyVGrid(columns: [GridItem(.adaptive(minimum: m.shape == .portrait ? 220 : 320), spacing: 12)], spacing: 12) {
                ForEach(m.covers) { item in
                    VStack(alignment: .leading, spacing: 8) {
                        Button { preview = item } label: {
                            LocalImage(path: path(item, m.shape), contentMode: .fit)
                                .aspectRatio(m.shape.ratio, contentMode: .fit)
                                .clipShape(RoundedRectangle(cornerRadius: Theme.rSmall))
                        }
                        .buttonStyle(.plain)
                        .help("点击放大预览")
                        Text(item.title).font(.system(size: 13, weight: .medium)).foregroundStyle(Theme.text).lineLimit(1)
                        Text(item.subtitle).font(Theme.caption).foregroundStyle(Theme.text2).lineLimit(1)
                        HStack {
                            if !item.has_cutout {
                                Text("未找到合适的人物抠图").font(Theme.caption).foregroundStyle(Theme.warning)
                            }
                            Spacer()
                            Button("导出…") { Task { await m.export(app.api, indexes: [item.index]) } }
                                .buttonStyle(.ghost).disabled(m.platforms.isEmpty)
                        }
                    }
                    .padding(10)
                    .card(radius: Theme.rMedium)
                }
            }
        }
    }

    private func footer(_ m: CoversModel) -> some View {
        HStack(spacing: 12) {
            if m.phase == .running {
                Text(m.phaseText).font(Theme.caption).foregroundStyle(Theme.text2)
                ProgressBar(value: m.progress, color: Theme.accent).frame(maxWidth: 360)
                Text("\(Int(m.progress * 100))%").font(.system(size: 11).monospacedDigit()).foregroundStyle(Theme.text3)
            } else if app.libraryPath == "" {
                Text("请先在「素材库」中选择素材库文件夹。").font(Theme.caption).foregroundStyle(Theme.warning)
            }
            Spacer()
            Button("完全重跑") { Task { await m.generate(app.api, fresh: true) } }
                .buttonStyle(.ghost).disabled(!m.canGenerate || app.libraryPath == "")
                .help("重新抽帧、评分和转写；默认会复用这个视频上次的分析结果")
            Button(m.phase == .running ? "生成中…" : m.phase == .done ? "换一批" : "生成封面") {
                Task { await m.generate(app.api) }
            }
                .buttonStyle(.primary).disabled(!m.canGenerate || app.libraryPath == "")
        }
        .padding(.horizontal, 24).frame(height: 56)
        .background(Theme.panelBG)
    }

    private func card<C: View>(@ViewBuilder _ c: () -> C) -> some View {
        c().padding(14).frame(maxWidth: .infinity, alignment: .leading)
            .background(RoundedRectangle(cornerRadius: Theme.rMedium).fill(Theme.card))
            .overlay(RoundedRectangle(cornerRadius: Theme.rMedium).strokeBorder(Theme.cardBorder))
    }

    private func chooseVideo() -> String? {
        let p = NSOpenPanel()
        p.canChooseFiles = true; p.canChooseDirectories = false; p.allowsMultipleSelection = false
        p.allowedContentTypes = [.movie, .audiovisualContent]
        p.message = String(localized: "选择要做封面的成片"); p.prompt = String(localized: "选择")
        return p.runModal() == .OK ? p.url?.path : nil
    }
}
