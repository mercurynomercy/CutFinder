import AppKit
import Observation
import SwiftUI
import UniformTypeIdentifiers

/// Subtitle export state. Lives on AppState so a running export keeps
/// polling while the user is on another tab.
@MainActor @Observable
final class SubtitlesModel {
    enum Phase { case idle, running, done, error }

    var videoPath: String?
    var outDir: String?
    var itt = true
    var srt = true
    var phase: Phase = .idle
    var progress: Double = 0
    var stage: String?
    var files: [String] = []
    var errorText: String?
    var modelDownloading = false
    private var attached = false

    /// Percent at which the backend switches from vocal separation to
    /// transcription (mirrors `_SEPARATION_WEIGHT` = 0.4 in the backend).
    static let separationWeight = 0.4

    var formats: [String] { (itt ? ["itt"] : []) + (srt ? ["srt"] : []) }
    var canExport: Bool { videoPath != nil && outDir != nil && !formats.isEmpty && phase != .running }

    var phaseText: String {
        if modelDownloading { return String(localized: "正在下载语音模型…") }
        if stage == "segment" { return String(localized: "AI 断句中…") }
        return progress < Self.separationWeight ? String(localized: "分离人声中…") : String(localized: "转写中…")
    }

    /// Re-attach to a subtitle job still running in the backend (e.g. after relaunch).
    func attach(_ api: APIClient) async {
        guard !attached else { return }
        attached = true
        guard phase != .running,
              let jobs = try? await api.jobs().jobs,
              let active = jobs.first(where: { $0.kind == "subtitle" && $0.isActive }) else { return }
        await follow(active.id, api)
    }

    func export(_ api: APIClient) async {
        guard canExport, let videoPath, let outDir else { return }
        phase = .running; files = []; progress = 0; stage = nil; errorText = nil
        modelDownloading = !((try? await api.subtitleModelReady()) ?? true)
        do {
            let ref = try await api.exportSubtitles(video: videoPath, outDir: outDir, formats: formats)
            await follow(ref.job_id, api)
        } catch {
            errorText = error.localizedDescription
            phase = .error
        }
    }

    private func follow(_ id: Int, _ api: APIClient) async {
        phase = .running
        // No client deadline: a long video's LLM line-break pass can exceed 30 min.
        while true {
            try? await Task.sleep(for: .seconds(1.5))
            do {
                let j = try await api.job(id)
                progress = j.progress
                stage = j.stage
                if progress > Self.separationWeight { modelDownloading = false }
                guard j.isTerminal else { continue }
                if j.status == "done", let r = try? await api.subtitleResult(id) {
                    files = r.files; phase = .done
                } else {
                    errorText = j.error ?? (j.status == "cancelled" ? String(localized: "任务已取消") : nil)
                    phase = .error
                }
                modelDownloading = false
                return
            } catch let e as APIError where e.status == 404 {
                errorText = String(localized: "任务已被删除"); phase = .error; return
            } catch { continue } // transient
        }
    }
}

struct SubtitlesView: View {
    @Environment(AppState.self) private var app

    var body: some View {
        @Bindable var m = app.subtitles
        VStack(spacing: 0) {
            HStack {
                Text("字幕导出").font(Theme.title).foregroundStyle(Theme.text)
                Spacer()
            }
            .padding(.horizontal, 24).frame(height: 56)
            Rectangle().fill(Theme.divider).frame(height: 1)
            ScrollView {
                VStack(alignment: .leading, spacing: 16) {
                    Text("选择剪好的成片和输出文件夹，CutFinder 会在本地转写音轨并生成字幕文件（可导入 Final Cut Pro）。字幕语言跟随设置中的「AI 输出语言」。")
                        .font(Theme.body).foregroundStyle(Theme.text2)
                        .fixedSize(horizontal: false, vertical: true)
                    pickCard(icon: "film", title: String(localized: "视频"), path: m.videoPath,
                             empty: String(localized: "还没有选择视频"), button: m.videoPath == nil ? String(localized: "选择视频…") : String(localized: "更换…")) {
                        if let p = chooseVideo() { m.videoPath = p }
                    }
                    pickCard(icon: "folder", title: String(localized: "输出文件夹"), path: m.outDir,
                             empty: String(localized: "还没有选择文件夹"), button: m.outDir == nil ? String(localized: "选择文件夹…") : String(localized: "更换…")) {
                        let start = m.videoPath.map { URL(fileURLWithPath: $0).deletingLastPathComponent() }
                        if let u = Panels.chooseDirectory(title: String(localized: "选择字幕输出文件夹"), start: start) { m.outDir = u.path }
                    }
                    card {
                        VStack(alignment: .leading, spacing: 10) {
                            SectionTitle(title: String(localized: "格式"), icon: "doc.text")
                            Toggle(isOn: $m.itt) {
                                VStack(alignment: .leading, spacing: 1) {
                                    Text("iTT").font(Theme.body)
                                    Text("Final Cut Pro 字幕（导入为字幕轨）").font(Theme.caption).foregroundStyle(Theme.text3)
                                }
                            }
                            Toggle(isOn: $m.srt) {
                                VStack(alignment: .leading, spacing: 1) {
                                    Text("SRT").font(Theme.body)
                                    Text("通用字幕格式").font(Theme.caption).foregroundStyle(Theme.text3)
                                }
                            }
                        }
                        .toggleStyle(.checkbox)
                    }
                    .disabled(m.phase == .running)
                    result(m)
                }
                .frame(maxWidth: 640, alignment: .leading)
                .padding(24)
                .frame(maxWidth: .infinity)
            }
            Rectangle().fill(Theme.divider).frame(height: 1)
            footer(m)
        }
        .background(Theme.mainBG)
        .task { await m.attach(app.api) }
    }

    @ViewBuilder private func result(_ m: SubtitlesModel) -> some View {
        if m.phase == .running && m.modelDownloading {
            Label("首次使用需下载语音模型（数 GB），仅需一次；下载完成后会自动开始转写。", systemImage: "arrow.down.circle")
                .font(Theme.caption).foregroundStyle(Theme.warning)
        }
        if m.phase == .error {
            Label(m.errorText.map { String(localized: "导出失败：\($0)。可在「后端日志」查看详情。") }
                      ?? String(localized: "导出失败。可在「后端日志」查看详情。"),
                  systemImage: "exclamationmark.triangle.fill")
                .font(Theme.body).foregroundStyle(Theme.error)
        }
        if m.phase == .done {
            card {
                VStack(alignment: .leading, spacing: 8) {
                    HStack {
                        Label("字幕已导出", systemImage: "checkmark.circle.fill")
                            .font(.system(size: 13, weight: .semibold)).foregroundStyle(Theme.success)
                        Spacer()
                        if !m.files.isEmpty {
                            Button("在 Finder 中显示") {
                                NSWorkspace.shared.activateFileViewerSelecting(m.files.map { URL(fileURLWithPath: $0) })
                            }
                            .buttonStyle(.ghost)
                        }
                    }
                    ForEach(m.files, id: \.self) { f in
                        Text(f).font(.system(size: 11).monospaced()).foregroundStyle(Theme.text2)
                            .textSelection(.enabled).lineLimit(1).truncationMode(.middle)
                    }
                }
            }
        }
    }

    private func footer(_ m: SubtitlesModel) -> some View {
        HStack(spacing: 12) {
            if m.phase == .running {
                Text(m.phaseText).font(Theme.caption).foregroundStyle(Theme.text2)
                ProgressBar(value: m.progress, color: Theme.accent).frame(maxWidth: 360)
                Text("\(Int(m.progress * 100))%").font(.system(size: 11).monospacedDigit()).foregroundStyle(Theme.text3)
                Spacer()
            } else {
                let fmts = m.formats.map { $0.uppercased() }.joined(separator: " + ")
                Text(m.canExport ? String(localized: "已就绪 — 将导出 \(fmts) 格式") : "")
                    .font(Theme.caption).foregroundStyle(Theme.text3)
                Spacer()
            }
            Button(m.phase == .running ? "导出中…" : "导出字幕") { Task { await m.export(app.api) } }
                .buttonStyle(.primary).disabled(!m.canExport)
        }
        .padding(.horizontal, 24).frame(height: 56)
        .background(Theme.panelBG)
    }

    private func pickCard(icon: String, title: String, path: String?, empty: String, button: String,
                          action: @escaping () -> Void) -> some View {
        card {
            HStack(spacing: 12) {
                Image(systemName: icon).font(.system(size: 18)).foregroundStyle(path == nil ? Theme.text3 : Theme.accent)
                    .frame(width: 28)
                VStack(alignment: .leading, spacing: 2) {
                    Text(title).font(.system(size: 13, weight: .medium)).foregroundStyle(Theme.text)
                    Text(path.map { URL(fileURLWithPath: $0).lastPathComponent } ?? empty)
                        .font(Theme.caption).foregroundStyle(path == nil ? Theme.text3 : Theme.text2)
                        .lineLimit(1).truncationMode(.middle)
                        .help(path ?? "")
                }
                Spacer()
                Button(button, action: action).buttonStyle(.ghost)
            }
        }
        .disabled(app.subtitles.phase == .running)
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
        p.message = String(localized: "选择要生成字幕的视频"); p.prompt = String(localized: "选择")
        return p.runModal() == .OK ? p.url?.path : nil
    }
}
