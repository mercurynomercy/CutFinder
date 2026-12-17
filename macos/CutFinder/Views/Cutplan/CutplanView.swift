import AppKit
import SwiftUI

/// Rough-cut director: conversations | chat with the director | shot list.
struct CutplanView: View {
    @Environment(AppState.self) private var app
    var body: some View {
        @Bindable var app = app
        let m = app.cut
        HStack(spacing: 0) {
            SessionList()
                .frame(width: 220)
                .background(Theme.panelBG)
            Rectangle().fill(Theme.divider).frame(width: 1)
            ChatPanel(showSettings: $app.showCutSettings)
                .frame(width: 420)
            Rectangle().fill(Theme.divider).frame(width: 1)
            ShotPanel()
                .frame(maxWidth: .infinity)
        }
        .task { await m.load(app.api) }
    }
}

// MARK: - Conversations

private struct SessionList: View {
    @Environment(AppState.self) private var app
    @State private var confirmDelete: CutSession?

    var body: some View {
        let m = app.cut
        VStack(spacing: 0) {
            HStack {
                Text("粗剪导演").font(Theme.title).foregroundStyle(Theme.text)
                Spacer()
                IconButton(icon: "square.and.pencil", help: String(localized: "新对话")) {
                    Task { await m.newSession(app.api) }
                }
            }
            .padding(.horizontal, 14).frame(height: 56)
            Rectangle().fill(Theme.divider).frame(height: 1)
            if m.sessions.isEmpty {
                Text("还没有对话").font(Theme.caption).foregroundStyle(Theme.text3)
                    .padding(16).frame(maxWidth: .infinity, alignment: .leading)
                Spacer()
            } else {
                ScrollView {
                    LazyVStack(spacing: 2) {
                        ForEach(m.sessions) { s in row(s, active: s.id == m.activeID) }
                    }
                    .padding(8)
                }
            }
        }
        .confirmationDialog("删除这个对话？", isPresented: Binding(get: { confirmDelete != nil }, set: { if !$0 { confirmDelete = nil } }),
                            presenting: confirmDelete) { s in
            Button("删除", role: .destructive) {
                Task {
                    do { try await m.delete(s.id, app.api) } catch { app.notify(.error, String(localized: "删除失败：\(error.localizedDescription)")) }
                }
            }
        } message: { _ in Text("对话和它生成的分镜表都会被删除，无法恢复。") }
    }

    private func row(_ s: CutSession, active: Bool) -> some View {
        HStack(spacing: 8) {
            if s.status == "running" {
                Circle().fill(Theme.accent).frame(width: 6, height: 6)
            } else if s.status == "waiting_for_input" {
                Circle().fill(Theme.warning).frame(width: 6, height: 6)
            } else if s.status == "error" {
                Circle().fill(Theme.error).frame(width: 6, height: 6)
            }
            Text(s.title.isEmpty ? String(localized: "未命名对话") : s.title)
                .font(.system(size: 13, weight: active ? .medium : .regular))
                .foregroundStyle(active ? Theme.accent : (s.title.isEmpty ? Theme.text3 : Theme.text))
                .lineLimit(1)
            Spacer(minLength: 0)
        }
        .padding(.horizontal, 10).frame(height: 34)
        .background(RoundedRectangle(cornerRadius: Theme.rSmall).fill(active ? Theme.selectedBG : .clear))
        .contentShape(Rectangle())
        .onTapGesture { Task { await app.cut.open(s.id, app.api) } }
        .contextMenu { Button("删除对话…", role: .destructive) { confirmDelete = s } }
        .help(Fmt.dateTime(s.updated_at))
    }
}

// MARK: - Chat

private struct ChatPanel: View {
    @Environment(AppState.self) private var app
    @Binding var showSettings: Bool
    @State private var input = ""
    @FocusState private var inputFocused: Bool

    var body: some View {
        let m = app.cut
        VStack(spacing: 0) {
            ScrollViewReader { proxy in
                ScrollView {
                    VStack(alignment: .leading, spacing: 12) {
                        if m.messages.isEmpty && !showProgress {
                            Text("描述你想要的初剪。素材日期、时长、视频类型没说的话，导演会先问你。")
                                .font(Theme.body).foregroundStyle(Theme.text3)
                                .multilineTextAlignment(.center)
                                .frame(maxWidth: 300).frame(maxWidth: .infinity).padding(.top, 160)
                        }
                        ForEach(Array(m.messages.enumerated()), id: \.offset) { i, msg in
                            if showProgress && i == progressAnchor { ProgressCard() }
                            Bubble(msg: msg)
                        }
                        if showProgress && progressAnchor >= m.messages.count { ProgressCard() }
                        if let p = m.pending, !m.busy { pendingOptions(p) }
                        Color.clear.frame(height: 1).id("bottom")
                    }
                    .padding(16)
                }
                .onChange(of: m.messages.count) { withAnimation { proxy.scrollTo("bottom") } }
                .onChange(of: m.progressLog.count) { proxy.scrollTo("bottom") }
            }
            Rectangle().fill(Theme.divider).frame(height: 1)
            composer
        }
        .background(Theme.mainBG)
    }

    private var showProgress: Bool { app.cut.busy || !app.cut.progressLog.isEmpty }

    /// While running the trajectory trails the request; once the reply lands it
    /// sits between the request and that reply.
    private var progressAnchor: Int {
        let m = app.cut
        return !m.busy && m.messages.last?.role == "assistant" ? m.messages.count - 1 : m.messages.count
    }

    @ViewBuilder private func pendingOptions(_ p: CutPending) -> some View {
        if let fields = p.fields, !fields.isEmpty {
            QuestionCard(fields: fields) { send($0) }.id(p)
        } else {
            FlowLayout(spacing: 6) {
                ForEach(p.options, id: \.self) { opt in
                    Button(opt) { send(opt) }.buttonStyle(.ghost)
                }
            }
        }
    }

    private var composer: some View {
        VStack(alignment: .leading, spacing: 8) {
            TextField("想剪什么？例如：帮我剪一条 vlog（没说的信息我会问你）",
                      text: $input, axis: .vertical)
                .textFieldStyle(.plain).font(Theme.body)
                .lineLimit(2...6)
                .focused($inputFocused)
                .padding(10)
                .background(RoundedRectangle(cornerRadius: Theme.rSmall).fill(Theme.fieldBG))
                .onKeyPress(.return, phases: .down) { press in
                    guard press.modifiers.contains(.command) else { return .ignored }
                    send(input)
                    return .handled
                }
            HStack {
                Button { showSettings = true } label: {
                    Label("导演设置", systemImage: "slider.horizontal.3")
                }
                .buttonStyle(.ghost)
                Spacer()
                Text("⌘↩ 发送").font(Theme.caption).foregroundStyle(Theme.text3)
                Button("发送") { send(input) }
                    .buttonStyle(.primary)
                    .disabled(app.cut.busy || input.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty)
            }
        }
        .padding(12)
        .background(Theme.panelBG)
    }

    private func send(_ text: String) {
        let t = text
        if t == input { input = "" }
        Task {
            do { try await app.cut.send(t, app.api) } catch {
                app.notify(.error, String(localized: "发送失败：\(error.localizedDescription)"))
            }
        }
    }
}

private struct Bubble: View {
    let msg: CutMessage
    var body: some View {
        let user = msg.role == "user"
        HStack {
            if user { Spacer(minLength: 40) }
            Text(msg.content)
                .font(Theme.body).foregroundStyle(user ? .white : Theme.text)
                .textSelection(.enabled)
                .padding(.horizontal, 12).padding(.vertical, 9)
                .background(
                    UnevenRoundedRectangle(topLeadingRadius: 12, bottomLeadingRadius: user ? 12 : 3,
                                           bottomTrailingRadius: user ? 3 : 12, topTrailingRadius: 12)
                        .fill(user ? Theme.accent : Theme.fieldBG))
            if !user { Spacer(minLength: 40) }
        }
    }
}

/// The director's step trajectory for the latest turn.
private struct ProgressCard: View {
    @Environment(AppState.self) private var app

    var body: some View {
        let m = app.cut
        VStack(alignment: .leading, spacing: 8) {
            HStack(spacing: 6) {
                Button {
                    withAnimation(Theme.animation) { m.progressOpen.toggle() }
                } label: {
                    HStack(spacing: 6) {
                        if m.busy { ProgressView().controlSize(.mini) }
                        Text(m.busy ? "导演正在工作 · \(m.progressLog.count) 步" : "生成过程 · \(m.progressLog.count) 步")
                            .font(.system(size: 12, weight: .medium)).foregroundStyle(Theme.text2)
                        Image(systemName: m.progressOpen ? "chevron.up" : "chevron.down")
                            .font(.system(size: 9, weight: .semibold)).foregroundStyle(Theme.text3)
                    }
                }
                .buttonStyle(.plain)
                Spacer()
                if let start = m.startedAt {
                    TimelineView(.periodic(from: .now, by: 1)) { ctx in
                        Text(Fmt.clock(ctx.date.timeIntervalSince(start)))
                            .font(.system(size: 11).monospacedDigit()).foregroundStyle(Theme.text3)
                    }
                }
                if m.busy {
                    Button("停止跟踪") { m.detach() }
                        .buttonStyle(.plain).font(Theme.caption).foregroundStyle(Theme.text2)
                        .help("后台仍会继续生成；重新打开这个对话即可继续查看")
                }
            }
            if m.busy {
                Text(m.progressLog.last ?? String(localized: "思考中…"))
                    .font(Theme.caption).foregroundStyle(Theme.text2).lineLimit(1)
            }
            if m.progressOpen && !m.progressLog.isEmpty {
                ScrollView {
                    VStack(alignment: .leading, spacing: 4) {
                        ForEach(Array(m.progressLog.enumerated()), id: \.offset) { i, p in
                            let current = m.busy && i == m.progressLog.count - 1
                            HStack(alignment: .firstTextBaseline, spacing: 6) {
                                Image(systemName: current ? "circle.dotted" : "checkmark")
                                    .font(.system(size: 9, weight: .bold))
                                    .foregroundStyle(current ? Theme.accent : Theme.success)
                                    .frame(width: 12)
                                Text(p).font(Theme.caption)
                                    .foregroundStyle(current ? Theme.text2 : Theme.text3)
                                    .fixedSize(horizontal: false, vertical: true)
                            }
                        }
                    }
                    .frame(maxWidth: .infinity, alignment: .leading)
                }
                .frame(maxHeight: 180)
                .defaultScrollAnchor(.bottom)
            }
            if m.busy {
                ProgressBar(value: m.dayFraction ?? 0, color: Theme.accent)
                    .opacity(m.dayFraction == nil ? 0.35 : 1)
            }
        }
        .padding(12)
        .background(RoundedRectangle(cornerRadius: Theme.rMedium).fill(Theme.card))
        .overlay(RoundedRectangle(cornerRadius: Theme.rMedium).strokeBorder(Theme.cardBorder))
    }
}

// MARK: - Shot list

/// Shots under one header: a shooting date (vlog) or a run of one topic (口播).
private struct ShotSection: Identifiable {
    let id: Int
    let title: String
    var shots: [(Int, CutShot)]
    var failure: String? = nil  // set → a day that failed to generate

    /// Shot sections with the failed days slotted in by date.
    static func sections(of plan: CutPlan) -> [ShotSection] {
        var out = shotSections(of: plan)
        for (n, f) in (plan.failed_days ?? []).sorted(by: { $0.date < $1.date }).enumerated() {
            let at = out.firstIndex { ($0.shots.first?.1.clip_date ?? "") > f.date } ?? out.endIndex
            out.insert(ShotSection(id: -1 - n, title: Fmt.day(f.date), shots: [], failure: f.reason), at: at)
        }
        return out
    }

    private static func shotSections(of plan: CutPlan) -> [ShotSection] {
        let numbered = plan.shots.enumerated().map { ($0.offset + 1, $0.element) }
        guard plan.video_type == "talking" else {
            let days = Dictionary(grouping: numbered) { $0.1.clip_date }
            return days.keys.sorted().enumerated().map { i, day in
                ShotSection(id: i, title: Fmt.day(day), shots: days[day] ?? [])
            }
        }
        var out: [ShotSection] = []
        for item in numbered {
            if out.last?.shots.last?.1.chapter == item.1.chapter {
                out[out.count - 1].shots.append(item)
            } else {
                out.append(ShotSection(id: out.count, title: item.1.chapter, shots: [item]))
            }
        }
        return out
    }
}

private struct ShotPanel: View {
    @Environment(AppState.self) private var app
    @State private var exporting = false

    var body: some View {
        let m = app.cut
        VStack(spacing: 0) {
            HStack(spacing: 10) {
                Text("分镜表").font(Theme.title).foregroundStyle(Theme.text)
                if m.busy {
                    HStack(spacing: 5) {
                        ProgressView().controlSize(.mini)
                        Text(m.dayIndex.flatMap { i in m.dayTotal.map { String(localized: "生成中 · 第 \(i)/\($0) 天") } } ?? String(localized: "生成中…"))
                            .font(.system(size: 11, weight: .semibold).monospacedDigit())
                    }
                    .foregroundStyle(Theme.accent)
                    .padding(.horizontal, 8).padding(.vertical, 3)
                    .background(Capsule().fill(Theme.accentLight))
                }
                Spacer()
                if let p = m.plan {
                    Text("\(p.shots.count) 个镜头").font(Theme.caption).foregroundStyle(Theme.text3)
                    Button {
                        NSPasteboard.general.clearContents()
                        NSPasteboard.general.setString(p.markdown, forType: .string)
                        app.notify(.success, String(localized: "已拷贝 Markdown 分镜表"))
                    } label: { Label("拷贝 Markdown", systemImage: "doc.on.doc") }
                    .buttonStyle(.ghost)
                    Button { sendToFinalCut() } label: { Label("发送到 Final Cut Pro", systemImage: "film.stack") }
                    .buttonStyle(.ghost)
                    .disabled(exporting || m.busy || p.shots.isEmpty)
                }
            }
            .padding(.horizontal, 20).frame(height: 56)
            Rectangle().fill(Theme.divider).frame(height: 1)
            if let plan = m.plan {
                ScrollView {
                    LazyVStack(alignment: .leading, spacing: 18, pinnedViews: [.sectionHeaders]) {
                        ForEach(ShotSection.sections(of: plan)) { section in
                            Section {
                                VStack(spacing: 8) {
                                    if let reason = section.failure {
                                        Label("生成失败：\(reason)", systemImage: "exclamationmark.triangle.fill")
                                            .font(Theme.caption).foregroundStyle(Theme.error)
                                            .frame(maxWidth: .infinity, alignment: .leading)
                                            .textSelection(.enabled)
                                    }
                                    ForEach(section.shots, id: \.0) { n, shot in
                                        ShotRow(index: n, shot: shot, showChapter: plan.video_type != "talking")
                                    }
                                }
                            } header: {
                                Text(section.title)
                                    .font(.system(size: 13, weight: .semibold)).foregroundStyle(Theme.text2)
                                    .frame(maxWidth: .infinity, alignment: .leading)
                                    .padding(.vertical, 6).background(Theme.mainBG)
                            }
                        }
                        summary(plan)
                    }
                    .padding(20)
                }
            } else {
                EmptyStateView(icon: "film", title: String(localized: "还没有分镜表"), detail: String(localized: "在左侧描述需求，导演会按拍摄日期逐天挑选片段。"))
            }
        }
        .background(Theme.mainBG)
    }

    /// Ask the engine for an FCPXML of the latest plan and hand it to Final Cut Pro,
    /// which asks for a library and creates a new project.
    private func sendToFinalCut() {
        guard let id = app.cut.activeID else { return }
        let ids = ["com.apple.FinalCut", "com.apple.FinalCutApp"]
        guard let fcp = ids.lazy.compactMap({ NSWorkspace.shared.urlForApplication(withBundleIdentifier: $0) }).first else {
            app.notify(.error, String(localized: "未找到 Final Cut Pro"))
            return
        }
        exporting = true
        Task {
            defer { exporting = false }
            do {
                let data = try await app.api.cutFCPXML(id)
                let file = FileManager.default.temporaryDirectory
                    .appendingPathComponent("CutFinder-\(id)-\(Int(Date().timeIntervalSince1970)).fcpxml")
                try data.write(to: file)
                _ = try await NSWorkspace.shared.open([file], withApplicationAt: fcp, configuration: NSWorkspace.OpenConfiguration())
                app.notify(.success, String(localized: "已发送到 Final Cut Pro"))
            } catch {
                app.report(error, String(localized: "发送到 Final Cut Pro 失败"))
            }
        }
    }

    private func summary(_ p: CutPlan) -> some View {
        var s = String(localized: "总时长：\(Fmt.clock(p.total_s))")
        if let lo = p.target_min_s, let hi = p.target_max_s {
            let mark = p.within_target ? " ✓" : " ⚠️"
            s += String(localized: "（目标 \(Fmt.clock(lo))–\(Fmt.clock(hi))\(mark)）")
            if !p.within_target { s += String(localized: " （该范围内素材有限，已尽量贴近）") }
        }
        return VStack(alignment: .leading, spacing: 6) {
            Text(s).font(.system(size: 13, weight: .medium))
                .foregroundStyle(p.within_target ? Theme.text2 : Theme.error)
            if !p.note.isEmpty {
                Text(p.note).font(Theme.caption).foregroundStyle(Theme.text2).textSelection(.enabled)
            }
        }
    }
}

private struct ShotRow: View {
    @Environment(AppState.self) private var app
    let index: Int
    let shot: CutShot
    var showChapter = true
    @State private var hovering = false

    var body: some View {
        HStack(alignment: .top, spacing: 12) {
            Text("\(index)").font(.system(size: 11).monospacedDigit()).foregroundStyle(Theme.text3)
                .frame(width: 22, alignment: .trailing).padding(.top, 2)
            thumb
            VStack(alignment: .leading, spacing: 4) {
                HStack(spacing: 6) {
                    Text(shot.roll == "a" ? "A-roll" : shot.roll == "b" ? "B-roll" : shot.roll == "photo" ? String(localized: "照片") : shot.roll)
                        .font(.system(size: 10, weight: .semibold))
                        .foregroundStyle(shot.roll == "a" ? Theme.rollA : shot.roll == "b" ? Theme.rollB : Theme.rollPhoto)
                    Text("\(tc(shot.in_s)) – \(tc(shot.out_s))")
                        .font(.system(size: 11, weight: .medium).monospaced()).foregroundStyle(Theme.text2)
                    Text("· \(Fmt.clock(max(0, shot.out_s - shot.in_s)))")
                        .font(.system(size: 11).monospacedDigit()).foregroundStyle(Theme.text3)
                    if showChapter, !shot.chapter.isEmpty, shot.chapter != shot.clip_date {
                        Text(shot.chapter).font(.system(size: 10)).foregroundStyle(Theme.text2)
                            .padding(.horizontal, 5).padding(.vertical, 1)
                            .background(RoundedRectangle(cornerRadius: 4).fill(Theme.fieldBG))
                    }
                }
                if !shot.content.isEmpty {
                    Text(shot.content).font(.system(size: 13, weight: .medium)).foregroundStyle(Theme.text)
                        .fixedSize(horizontal: false, vertical: true)
                }
                if !shot.rationale.isEmpty {
                    Text(shot.rationale).font(Theme.caption).foregroundStyle(Theme.text2)
                        .fixedSize(horizontal: false, vertical: true)
                }
                if !shot.clip_label.isEmpty {
                    Text(shot.clip_label).font(.system(size: 10).monospaced()).foregroundStyle(Theme.text3).lineLimit(1)
                }
            }
            .textSelection(.enabled)
            Spacer(minLength: 0)
        }
        .padding(12)
        .background(RoundedRectangle(cornerRadius: Theme.rMedium).fill(Theme.card))
        .overlay(RoundedRectangle(cornerRadius: Theme.rMedium).strokeBorder(Theme.cardBorder))
        .contextMenu {
            if let p = shot.clip_path {
                Button("播放") { app.open(p) }
                Button("在 Finder 中显示") { app.reveal(p) }
            }
            Button("在素材库中查看") { app.tab = .library; app.selectedClipID = shot.clip_id }
        }
    }

    @ViewBuilder private var thumb: some View {
        let local = app.clips.first { $0.id == shot.clip_id }?.thumbnail_path
        Group {
            if let local { LocalImage(path: local) }
            else if let ref = shot.thumb_ref { RemoteImage(url: app.api.absolute(ref)) }
            else { Theme.thumbBG }
        }
        .frame(width: 128, height: 72)
        .clipShape(RoundedRectangle(cornerRadius: 6))
        .overlay {
            if hovering, shot.clip_path != nil {
                Image(systemName: "play.fill").font(.system(size: 14)).foregroundStyle(.white)
                    .frame(width: 32, height: 32).background(Circle().fill(.black.opacity(0.55)))
            }
        }
        .onHover { hovering = $0 }
        .onTapGesture { if let p = shot.clip_path { app.open(p) } }
        .help(shot.clip_path ?? "")
    }

    /// `HH:MM:SS` source timecode.
    private func tc(_ s: Double) -> String {
        let t = Int(max(0, s).rounded())
        return String(format: "%02d:%02d:%02d", t / 3600, t % 3600 / 60, t % 60)
    }
}
