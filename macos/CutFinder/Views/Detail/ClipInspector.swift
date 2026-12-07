import AppKit
import SwiftUI

/// Right-hand panel for the selected clip.
struct ClipInspector: View {
    @Environment(AppState.self) private var app
    let clipID: Int

    @State private var clip: ClipDetail?
    @State private var loadError: String?
    @State private var reanalyzing = false
    @State private var suggesting = false
    @State private var newTag = ""
    @State private var showAllSegments = false

    var body: some View {
        VStack(spacing: 0) {
            HStack {
                Text("素材详情").font(Theme.title).foregroundStyle(Theme.text)
                Spacer()
                IconButton(icon: "xmark", help: String(localized: "关闭  Esc")) { app.selectedClipID = nil }
                    .keyboardShortcut(.cancelAction)
            }
            .padding(.horizontal, 16).frame(height: 52)
            Rectangle().fill(Theme.divider).frame(height: 1)

            if let clip {
                ScrollView { content(clip).padding(16) }
                if clip.roll != .photo { footer(clip) }
            } else if let loadError {
                EmptyStateView(icon: "exclamationmark.triangle", title: String(localized: "无法读取素材"), detail: loadError)
            } else {
                ProgressView().frame(maxWidth: .infinity, maxHeight: .infinity)
            }
        }
        .background(Theme.panelBG)
        .task(id: app.detailRevision) { await load() }
    }

    private func load() async {
        do { clip = try await app.api.clip(clipID); loadError = nil }
        catch { loadError = error.localizedDescription }
    }

    // MARK: Content

    @ViewBuilder private func content(_ c: ClipDetail) -> some View {
        VStack(alignment: .leading, spacing: 18) {
            preview(c)
            header(c)
            if let err = c.error, !err.isEmpty {
                Label(err, systemImage: "exclamationmark.triangle.fill")
                    .font(.system(size: 12)).foregroundStyle(Theme.warning)
                    .padding(10).frame(maxWidth: .infinity, alignment: .leading)
                    .background(RoundedRectangle(cornerRadius: Theme.rSmall).fill(Theme.warning.opacity(0.08)))
            }
            if let text = (c.roll == .a ? c.summary : c.description), !text.isEmpty {
                VStack(alignment: .leading, spacing: 6) {
                    FieldLabel(title: c.roll == .a ? String(localized: "AI 简介") : String(localized: "画面描述"))
                    Text(text).font(.system(size: 13)).foregroundStyle(Theme.text).textSelection(.enabled)
                        .fixedSize(horizontal: false, vertical: true)
                }
            }
            tagEditor(c)
            if c.roll != .photo { keyframes(c) }
            if c.roll == .a, let t = c.transcript, !t.full_text.trimmingCharacters(in: .whitespaces).isEmpty {
                transcript(t)
            }
            metadata(c)
        }
    }

    private func preview(_ c: ClipDetail) -> some View {
        Color.clear
            .aspectRatio(16 / 9, contentMode: .fit)
            .overlay { LocalImage(path: c.thumbnail_path) }
            .clipShape(RoundedRectangle(cornerRadius: Theme.rMedium))
            .overlay {
                Button { app.open(c.playablePath) } label: {
                    Image(systemName: c.roll == .photo ? "arrow.up.left.and.arrow.down.right" : "play.fill")
                        .font(.system(size: 18, weight: .semibold)).foregroundStyle(.white)
                        .frame(width: 48, height: 48)
                        .background(Circle().fill(.black.opacity(0.55)))
                }
                .buttonStyle(.plain)
                .help(c.roll == .photo ? "打开照片" : "播放视频")
            }
    }

    private func header(_ c: ClipDetail) -> some View {
        VStack(alignment: .leading, spacing: 8) {
            HStack(alignment: .firstTextBaseline, spacing: 8) {
                RollBadge(roll: c.roll)
                Text(c.displayName).font(.system(size: 13, weight: .medium, design: .monospaced))
                    .foregroundStyle(Theme.text).lineLimit(2).textSelection(.enabled)
            }
            if let d = c.captureDate {
                HStack(spacing: 4) {
                    Image(systemName: "calendar").font(.system(size: 11))
                    Text(d.formatted(date: .long, time: .shortened))
                    if c.date_source == "file" {
                        Text("· 取自文件创建时间").foregroundStyle(Theme.warning)
                            .help("素材内没有嵌入拍摄时间，日期取自文件创建时间，可能不准确。")
                    }
                }
                .font(.system(size: 12)).foregroundStyle(Theme.text2)
            }
            if c.roll != .photo {
                HStack(spacing: 8) {
                    Text("类型").font(.system(size: 12)).foregroundStyle(Theme.text2)
                    PillSegmented(items: [(RollType.a, String(localized: "A-roll 口播")), (RollType.b, String(localized: "B-roll 空镜"))],
                                  selection: Binding(get: { c.roll ?? .b }, set: { correctRoll($0) }))
                        .frame(width: 210)
                    if c.roll_source == "manual" {
                        Text("已手动修正").font(Theme.caption).foregroundStyle(Theme.accent)
                    }
                }
            }
        }
    }

    private func tagEditor(_ c: ClipDetail) -> some View {
        VStack(alignment: .leading, spacing: 8) {
            FieldLabel(title: String(localized: "标签"))
            if !c.tags.isEmpty {
                FlowLayout(spacing: 5) {
                    ForEach(Array(c.tags.enumerated()), id: \.element.name) { i, t in
                        TagChip(name: t.name, manual: t.source == "manual") {
                            var next = c.tags; next.remove(at: i); saveTags(next)
                        }
                    }
                }
            }
            HStack(spacing: 6) {
                TextField("添加标签", text: $newTag)
                    .textFieldStyle(.plain).font(.system(size: 12))
                    .padding(.horizontal, 8).frame(height: 26)
                    .background(RoundedRectangle(cornerRadius: Theme.rSmall).fill(Theme.fieldBG))
                    .onSubmit(addTag)
                Button("添加", action: addTag).buttonStyle(.ghost)
                    .disabled(newTag.trimmingCharacters(in: .whitespaces).isEmpty)
            }
        }
    }

    private func keyframes(_ c: ClipDetail) -> some View {
        VStack(alignment: .leading, spacing: 8) {
            HStack {
                FieldLabel(title: String(localized: "剪辑点建议"))
                Button {
                    runJob($suggesting) { try await app.api.suggestKeyframes(c.id) }
                } label: {
                    HStack(spacing: 4) {
                        if suggesting { ProgressView().controlSize(.mini) }
                        Text(suggesting ? "生成中…" : ((c.keyframes ?? []).isEmpty ? "生成建议" : "重新生成"))
                    }
                }
                .buttonStyle(.ghost).disabled(suggesting)
            }
            let kfs = c.keyframes ?? []
            if kfs.isEmpty {
                Text("还没有剪辑点建议").font(Theme.caption).foregroundStyle(Theme.text3)
            }
            ForEach(kfs, id: \.rank) { k in
                HStack(alignment: .top, spacing: 10) {
                    Group {
                        if k.has_frame { RemoteImage(url: app.api.keyframeImageURL(c.id, rank: k.rank)) }
                        else { Theme.thumbBG }
                    }
                    .frame(width: 80, height: 45)
                    .clipShape(RoundedRectangle(cornerRadius: 6))
                    VStack(alignment: .leading, spacing: 3) {
                        Text("\(Fmt.clock(k.start_s))–\(Fmt.clock(k.end_s))")
                            .font(.system(size: 12, weight: .medium).monospacedDigit()).foregroundStyle(Theme.text)
                        if let r = k.reason, !r.isEmpty {
                            Text(r).font(.system(size: 11)).foregroundStyle(Theme.text2).lineLimit(3).help(r)
                        }
                    }
                    Spacer(minLength: 0)
                }
                .padding(8).card(radius: Theme.rSmall)
            }
        }
    }

    private func transcript(_ t: Transcript) -> some View {
        VStack(alignment: .leading, spacing: 8) {
            HStack {
                FieldLabel(title: String(localized: "转写文本"))
                Button("拷贝") {
                    NSPasteboard.general.clearContents()
                    NSPasteboard.general.setString(t.full_text, forType: .string)
                }
                .buttonStyle(.ghost)
            }
            if t.segments.isEmpty {
                Text(t.full_text).font(.system(size: 13)).foregroundStyle(Theme.text).textSelection(.enabled)
            } else {
                let segs = showAllSegments ? t.segments : Array(t.segments.prefix(30))
                VStack(alignment: .leading, spacing: 4) {
                    ForEach(Array(segs.enumerated()), id: \.offset) { _, s in
                        HStack(alignment: .firstTextBaseline, spacing: 8) {
                            Text(Fmt.clock(s.start_s)).font(Theme.mono(11)).foregroundStyle(Theme.text3)
                                .frame(width: 36, alignment: .trailing)
                            Text(s.text).font(.system(size: 12)).foregroundStyle(Theme.text)
                                .fixedSize(horizontal: false, vertical: true)
                        }
                    }
                }
                .textSelection(.enabled)
                if t.segments.count > 30 {
                    Button(showAllSegments ? "收起" : "显示全部 \(t.segments.count) 段") { showAllSegments.toggle() }
                        .buttonStyle(.ghost)
                }
            }
        }
    }

    private func metadata(_ c: ClipDetail) -> some View {
        VStack(alignment: .leading, spacing: 6) {
            FieldLabel(title: String(localized: "文件信息"))
            if let d = c.duration_s, c.roll != .photo { row(String(localized: "时长"), Fmt.clock(d)) }
            if let w = c.width, let h = c.height { row(String(localized: "分辨率"), "\(w)×\(h)") }
            if let f = c.fps, f > 0 { row(String(localized: "帧率"), String(format: "%.2f fps", f)) }
            if let codec = c.codec { row(String(localized: "编码"), codec) }
            pathRow(String(localized: "整理后副本"), c.library_path)
            pathRow(String(localized: "原始文件（只读）"), c.source_path)
        }
    }

    private func row(_ k: String, _ v: String) -> some View {
        HStack {
            Text(k).foregroundStyle(Theme.text2)
            Spacer()
            Text(v).foregroundStyle(Theme.text).textSelection(.enabled)
        }
        .font(.system(size: 12))
    }

    @ViewBuilder private func pathRow(_ k: String, _ path: String?) -> some View {
        if let path, !path.isEmpty {
            VStack(alignment: .leading, spacing: 2) {
                HStack {
                    Text(k).font(.system(size: 12)).foregroundStyle(Theme.text2)
                    Spacer()
                    IconButton(icon: "magnifyingglass", help: String(localized: "在 Finder 中显示"), size: 20) { app.reveal(path) }
                }
                Text(path).font(Theme.mono(11)).foregroundStyle(Theme.text3).textSelection(.enabled)
                    .fixedSize(horizontal: false, vertical: true)
            }
            .padding(.top, 4)
        }
    }

    private func footer(_ c: ClipDetail) -> some View {
        HStack {
            Text("重新分析会按当前 A/B 类型重跑 AI。").font(Theme.caption).foregroundStyle(Theme.text3)
            Spacer()
            Button {
                runJob($reanalyzing) { try await app.api.reanalyze(c.id) }
            } label: {
                HStack(spacing: 5) {
                    if reanalyzing { ProgressView().controlSize(.mini) } else { Image(systemName: "arrow.clockwise") }
                    Text(reanalyzing ? "分析中…" : "重新分析")
                }
            }
            .buttonStyle(.primary).disabled(reanalyzing)
        }
        .padding(.horizontal, 16).frame(height: 52)
        .overlay(alignment: .top) { Rectangle().fill(Theme.divider).frame(height: 1) }
    }

    // MARK: Actions

    private func correctRoll(_ roll: RollType) {
        guard let c = clip, c.roll != roll else { return }
        Task {
            do {
                let r = try await app.api.correctRoll(c.id, roll)
                clip?.roll_type = roll.rawValue
                clip?.roll_source = "manual"
                if let lp = r.library_path { clip?.library_path = lp }
                await app.refreshClips()
            } catch { app.report(error, String(localized: "修正类型失败")) }
        }
    }

    private func addTag() {
        let name = newTag.trimmingCharacters(in: .whitespaces)
        guard let c = clip, !name.isEmpty else { return }
        newTag = ""
        guard !c.tags.contains(where: { $0.name == name }) else { return }
        saveTags(c.tags + [TagItem(name: name, source: "manual")])
    }

    private func saveTags(_ tags: [TagItem]) {
        guard let c = clip else { return }
        Task {
            do {
                try await app.api.setTags(c.id, tags)
                clip?.tags = tags
                await app.refreshClips()
            } catch { app.report(error, String(localized: "保存标签失败")) }
        }
    }

    /// Start a job, wait for it to finish, then reload this clip.
    private func runJob(_ busy: Binding<Bool>, _ start: @escaping () async throws -> JobRef) {
        guard !busy.wrappedValue else { return }
        busy.wrappedValue = true
        Task {
            defer { busy.wrappedValue = false }
            do {
                let ref = try await start()
                await app.refreshJobs()
                await app.api.waitForJob(ref.job_id, timeout: 10 * 60)
                await load()
                await app.refreshClips()
            } catch { app.report(error) }
        }
    }
}
