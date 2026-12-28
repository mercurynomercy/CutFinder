import AppKit
import SwiftUI

/// Rough-cut director: conversations | chat with the director | shot list | notes.
///
/// Wide windows (full screen) show all four columns. At normal width the
/// conversation list and the notes panel start hidden and open from their
/// toggle buttons; the shot list then shows a todo banner and inline day notes.
struct CutplanView: View {
    @Environment(AppState.self) private var app
    /// Content width (window minus the icon rail) from which everything is shown.
    static let wideWidth: CGFloat = 1500

    var body: some View {
        @Bindable var app = app
        let m = app.cut
        GeometryReader { geo in
            let wide = geo.size.width >= Self.wideWidth
            let sessions = m.showSessions ?? wide
            let notes = (m.showNotes ?? wide) && m.plan != nil
            HStack(spacing: 0) {
                if sessions {
                    SessionList()
                        .frame(width: 220)
                        .background(Theme.panelBG)
                        .transition(.move(edge: .leading).combined(with: .opacity))
                    Rectangle().fill(Theme.divider).frame(width: 1)
                }
                ChatPanel(showSettings: $app.showCutSettings, sessionsShown: sessions)
                    .frame(width: wide ? 400 : 360)
                Rectangle().fill(Theme.divider).frame(width: 1)
                ShotPanel(notesShown: notes)
                    .frame(minWidth: 420, maxWidth: .infinity)
                if notes, let plan = m.plan {
                    Rectangle().fill(Theme.divider).frame(width: 1)
                    CutplanInspector(plan: plan) { withAnimation(Theme.animation) { m.showNotes = false } }
                        .frame(width: Theme.inspectorWidth)
                        .transition(.move(edge: .trailing).combined(with: .opacity))
                }
            }
            .animation(Theme.animation, value: sessions)
            .animation(Theme.animation, value: notes)
        }
        .task {
            await m.load(app.api)
            await m.refreshEffects(app.api)  // effects may have been switched on or off meanwhile
        }
        .onChange(of: app.showCutSettings) { _, open in if !open { Task { await m.refreshEffects(app.api) } } }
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
                IconButton(icon: "sidebar.left", help: String(localized: "隐藏对话列表")) {
                    withAnimation(Theme.animation) { m.showSessions = false }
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
    let sessionsShown: Bool
    @State private var input = ""
    @FocusState private var inputFocused: Bool

    var body: some View {
        let m = app.cut
        let items = timeline
        VStack(spacing: 0) {
            header
            Rectangle().fill(Theme.divider).frame(height: 1)
            ScrollViewReader { proxy in
                ScrollView {
                    VStack(alignment: .leading, spacing: 12) {
                        if items.isEmpty {
                            Text("描述你想要的初剪。素材日期、时长、视频类型没说的话，导演会先问你。")
                                .font(Theme.body).foregroundStyle(Theme.text3)
                                .multilineTextAlignment(.center)
                                .frame(maxWidth: 300).frame(maxWidth: .infinity).padding(.top, 160)
                        }
                        ForEach(items) { item in
                            switch item {
                            case .message(_, let msg, let isFinal):
                                VStack(alignment: .leading, spacing: 6) {
                                    Bubble(msg: msg)
                                    if isFinal { resultChips }
                                }
                            case .trace(let turn, let events, let running):
                                GenerationTrace(turn: turn, events: events, running: running)
                            }
                        }
                        if let p = m.pending, !m.busy { pendingOptions(p) }
                        Color.clear.frame(height: 1).id("bottom")
                    }
                    .padding(16)
                }
                .onChange(of: m.messages.count) { withAnimation { proxy.scrollTo("bottom") } }
                .onChange(of: m.events.count) { if m.busy { proxy.scrollTo("bottom") } }
            }
            Rectangle().fill(Theme.divider).frame(height: 1)
            composer
        }
        .background(Theme.mainBG)
    }

    private var header: some View {
        let m = app.cut
        let title = m.sessions.first { $0.id == m.activeID }?.title ?? ""
        return HStack(spacing: 8) {
            if !sessionsShown {
                IconButton(icon: "sidebar.left", help: String(localized: "显示对话列表")) {
                    withAnimation(Theme.animation) { m.showSessions = true }
                }
                IconButton(icon: "square.and.pencil", help: String(localized: "新对话")) {
                    Task { await m.newSession(app.api) }
                }
            }
            Text(title.isEmpty ? String(localized: "新对话") : title)
                .font(.system(size: 13, weight: .semibold)).foregroundStyle(Theme.text).lineLimit(1)
            Spacer()
        }
        .padding(.horizontal, 14).frame(height: 56)
    }

    /// Messages with each turn's trace slotted in: after the user message that
    /// started the turn, before the director's reply.
    private var timeline: [ChatItem] {
        let m = app.cut
        let byTurn = Dictionary(grouping: m.events, by: \.turn)
        let lastAssistant = m.messages.lastIndex { $0.role == "assistant" }
        var out: [ChatItem] = []
        var turn = 0
        var placed = Set<Int>()
        var flushed = false
        // Traces still without a reply go after the started messages, above
        // any queued ones.
        func flush() {
            guard !flushed else { return }
            flushed = true
            for t in byTurn.keys.sorted() where !placed.contains(t) {
                out.append(.trace(turn: t, events: byTurn[t] ?? [], running: m.busy && t == turn))
            }
            if m.busy && byTurn[turn] == nil {
                out.append(.trace(turn: turn, events: [], running: true))
            }
        }
        for (i, msg) in m.messages.enumerated() {
            if msg.queued == true { flush() } else if msg.role == "user" { turn += 1 }
            if msg.role == "assistant", let ev = byTurn[turn], !placed.contains(turn) {
                out.append(.trace(turn: turn, events: ev, running: false))
                placed.insert(turn)
            }
            out.append(.message(index: i, msg: msg, isFinal: !m.busy && i == lastAssistant && m.plan != nil))
        }
        flush()
        return out
    }

    /// Shot count, length and open todos under the director's latest reply.
    @ViewBuilder private var resultChips: some View {
        if let p = app.cut.plan, !p.shots.isEmpty {
            HStack(spacing: 6) {
                TagChip(name: String(localized: "\(p.shots.count) 个镜头 · \(Fmt.clock(p.total_s))"))
                let n = p.todoItems.count
                if n > 0 {
                    Button {
                        withAnimation(Theme.animation) { app.cut.showNotes = true }
                    } label: {
                        Label("\(n) 项需要你处理", systemImage: "exclamationmark.triangle.fill")
                            .font(.system(size: 11, weight: .medium)).foregroundStyle(Theme.warning)
                            .padding(.horizontal, 8).padding(.vertical, 3)
                            .background(Capsule().fill(Theme.warning.opacity(0.1)))
                    }
                    .buttonStyle(.plain)
                    .help("打开导演笔记")
                }
            }
        }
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
                    .disabled(input.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty)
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
            VStack(alignment: .trailing, spacing: 4) {
                Text(msg.content)
                    .font(Theme.body).foregroundStyle(user ? .white : Theme.text)
                    .textSelection(.enabled)
                    .padding(.horizontal, 12).padding(.vertical, 9)
                    .background(
                        UnevenRoundedRectangle(topLeadingRadius: 12, bottomLeadingRadius: user ? 12 : 3,
                                               bottomTrailingRadius: user ? 3 : 12, topTrailingRadius: 12)
                            .fill(user ? Theme.accent : Theme.fieldBG))
                    .opacity(msg.queued == true ? 0.55 : 1)
                if msg.queued == true {
                    Label("排队中，当前这轮完成后处理", systemImage: "clock")
                        .font(Theme.caption).foregroundStyle(Theme.text3)
                }
            }
            if !user { Spacer(minLength: 40) }
        }
    }
}

private enum ChatItem: Identifiable {
    case message(index: Int, msg: CutMessage, isFinal: Bool)
    case trace(turn: Int, events: [CutEvent], running: Bool)

    var id: String {
        switch self {
        case .message(let i, _, _): "m\(i)"
        case .trace(let t, _, _): "t\(t)"
        }
    }
}

// MARK: - Shot list

/// Shots under one header: a shooting date (vlog) or a run of one topic (口播).
private struct ShotSection: Identifiable {
    let id: Int
    let title: String
    var shots: [(Int, CutShot)]
    var failure: String? = nil  // set → a day that failed to generate
    var failedDate = ""

    /// The shooting date this section belongs to (for notes and scrolling).
    var day: String { shots.first?.1.clip_date ?? failedDate }

    /// Shot sections with the failed days slotted in by date.
    static func sections(of plan: CutPlan) -> [ShotSection] {
        var out = shotSections(of: plan)
        for (n, f) in (plan.failed_days ?? []).sorted(by: { $0.date < $1.date }).enumerated() {
            let at = out.firstIndex { ($0.shots.first?.1.clip_date ?? "") > f.date } ?? out.endIndex
            out.insert(ShotSection(id: -1 - n, title: Fmt.day(f.date), shots: [], failure: f.reason, failedDate: f.date), at: at)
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
    let notesShown: Bool
    @State private var exporting = false
    @State private var openNotes: Set<String> = []
    @State private var width: CGFloat = 0

    var body: some View {
        let m = app.cut
        ScrollViewReader { proxy in
            VStack(spacing: 0) {
                header(proxy)
                Rectangle().fill(Theme.divider).frame(height: 1)
                if let plan = m.plan {
                    let hosts = plan.coverHosts
                    let effects = Dictionary(grouping: m.effects, by: \.shot)
                    ScrollView {
                        LazyVStack(alignment: .leading, spacing: 18, pinnedViews: [.sectionHeaders]) {
                            if !notesShown { todoBanner(plan) }
                            ForEach(ShotSection.sections(of: plan)) { section in
                                Section {
                                    VStack(spacing: 8) {
                                        if !notesShown, let note = plan.day_notes?.first(where: { $0.date == section.day && !$0.text.isEmpty }) {
                                            inlineNote(note)
                                        }
                                        if let reason = section.failure {
                                            Label("生成失败：\(reason)", systemImage: "exclamationmark.triangle.fill")
                                                .font(Theme.caption).foregroundStyle(Theme.error)
                                                .frame(maxWidth: .infinity, alignment: .leading)
                                                .textSelection(.enabled)
                                        }
                                        ForEach(section.shots, id: \.0) { n, shot in
                                            ShotRow(index: n, shot: shot, host: hosts[n], effects: effects[n] ?? [], showChapter: plan.video_type != "talking")
                                                .padding(.leading, hosts[n] == nil ? 0 : 24)
                                        }
                                    }
                                    .id("day-\(section.day)")
                                } header: {
                                    sectionHeader(section, plan)
                                }
                            }
                            summary(plan, legacyNote: !notesShown && (plan.day_notes ?? []).isEmpty ? plan.note : "")
                        }
                        .padding(20)
                        .frame(maxWidth: 940)
                        .frame(maxWidth: .infinity)
                    }
                } else {
                    EmptyStateView(icon: "film", title: String(localized: "还没有分镜表"), detail: String(localized: "在左侧描述需求，导演会按拍摄日期逐天挑选片段。"))
                }
            }
            .onChange(of: m.scrollToDay) {
                guard let d = m.scrollToDay else { return }
                withAnimation(Theme.animation) { proxy.scrollTo("day-\(d)", anchor: .top) }
                m.scrollToDay = nil
            }
        }
        .background(Theme.mainBG)
    }

    /// Too narrow for one header row: the count and date chips go on a second one.
    private var narrow: Bool { width > 0 && width < (app.cut.busy ? 600 : 470) }

    @ViewBuilder private var planInfo: some View {
        let m = app.cut
        if let p = m.plan {
            let effects = m.effects.count
            Group {
                if effects > 0 { Text("\(p.shots.count) 个镜头 · \(Fmt.clock(p.total_s)) · \(effects) 处特效") }
                else { Text("\(p.shots.count) 个镜头 · \(Fmt.clock(p.total_s))") }
            }
            .font(Theme.caption).foregroundStyle(Theme.text3)
            .fixedSize()
            let days = p.shotDays
            if days.count > 1 && p.video_type != "talking" {
                DayStrip(days: days) { m.scrollToDay = $0 }
                    .frame(maxWidth: 360)
            }
        }
    }

    private func header(_ proxy: ScrollViewProxy) -> some View {
        let m = app.cut
        let row = HStack(spacing: 10) {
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
                .fixedSize()
            }
            if !narrow { planInfo }
            Spacer()
            if let p = m.plan {
                // Narrow panel (notes open at normal width): icons only.
                ViewThatFits(in: .horizontal) {
                    HStack(spacing: 10) {
                        Button { copyMarkdown(p) } label: { Label("拷贝 Markdown", systemImage: "doc.on.doc") }
                            .buttonStyle(.ghost).fixedSize()
                        Button { sendToFinalCut() } label: { Label("发送到 Final Cut Pro", systemImage: "film.stack") }
                            .buttonStyle(.ghost).fixedSize()
                            .disabled(exporting || m.busy || p.shots.isEmpty)
                    }
                    HStack(spacing: 4) {
                        IconButton(icon: "doc.on.doc", help: String(localized: "拷贝 Markdown")) { copyMarkdown(p) }
                        IconButton(icon: "film.stack", help: String(localized: "发送到 Final Cut Pro")) { sendToFinalCut() }
                            .disabled(exporting || m.busy || p.shots.isEmpty)
                    }
                }
                if !notesShown {
                    let n = p.todoItems.count
                    IconButton(icon: "sidebar.right",
                               help: n > 0 ? String(localized: "显示导演笔记（\(n) 项需要你处理）") : String(localized: "显示导演笔记")) {
                        withAnimation(Theme.animation) { m.showNotes = true }
                    }
                    .overlay(alignment: .topTrailing) {
                        if n > 0 {
                            Circle().fill(Theme.warning).frame(width: 7, height: 7).offset(x: -3, y: 3)
                        }
                    }
                }
            }
        }
        .frame(height: 56)
        return VStack(spacing: 0) {
            row
            if narrow, m.plan != nil {
                HStack(spacing: 10) {
                    planInfo
                    Spacer(minLength: 0)
                }
                .padding(.bottom, 8)
            }
        }
        .padding(.horizontal, 20)
        .onGeometryChange(for: CGFloat.self) { $0.size.width } action: { width = $0 }
    }

    private func copyMarkdown(_ p: CutPlan) {
        NSPasteboard.general.clearContents()
        NSPasteboard.general.setString(p.markdown, forType: .string)
        app.notify(.success, String(localized: "已拷贝 Markdown 分镜表"))
    }

    /// At normal width the notes panel is closed, so the todos get a banner.
    @ViewBuilder private func todoBanner(_ plan: CutPlan) -> some View {
        let items = plan.todoItems
        if !items.isEmpty {
            HStack(spacing: 8) {
                Image(systemName: "exclamationmark.triangle.fill").foregroundStyle(Theme.warning)
                (Text("\(items.count) 项需要你处理：").fontWeight(.semibold) + Text(items.map(\.text).joined(separator: "；")))
                    .lineLimit(1).truncationMode(.tail)
                Spacer(minLength: 8)
                Button("查看") { withAnimation(Theme.animation) { app.cut.showNotes = true } }
                    .buttonStyle(.plain).foregroundStyle(Theme.accent).fontWeight(.medium)
            }
            .font(.system(size: 12)).foregroundStyle(Theme.text)
            .padding(10)
            .background(RoundedRectangle(cornerRadius: Theme.rSmall).fill(Theme.warning.opacity(0.08)))
        }
    }

    private func sectionHeader(_ section: ShotSection, _ plan: CutPlan) -> some View {
        let shots = section.shots.map(\.1)
        let total = shots.timelineSeconds
        let todo = plan.day_notes?.first { $0.date == section.day }?.todo.count ?? 0
        return HStack(alignment: .firstTextBaseline, spacing: 8) {
            Text(section.title)
                .font(.system(size: 14, weight: .semibold)).foregroundStyle(Theme.text)
            if !shots.isEmpty {
                let a = shots.filter { $0.roll == "a" }.count
                Text("\(shots.count) 个镜头 · \(Fmt.clock(total)) · A \(a) / B \(shots.count - a)")
                    .font(Theme.caption).foregroundStyle(Theme.text3)
            }
            Spacer()
            if todo > 0 {
                Text("\(todo) 项待处理").font(.system(size: 11, weight: .medium)).foregroundStyle(Theme.warning)
            }
        }
        .frame(maxWidth: .infinity, alignment: .leading)
        .padding(.vertical, 6).background(Theme.mainBG)
    }

    /// The day's note, two lines until expanded (only when the notes panel is closed).
    private func inlineNote(_ n: DayNote) -> some View {
        let open = openNotes.contains(n.date)
        return VStack(alignment: .leading, spacing: 4) {
            HStack(spacing: 6) {
                Text("导演笔记").font(.system(size: 11, weight: .semibold)).foregroundStyle(Theme.text2)
                if n.revised {
                    Text("审片后已改").font(.system(size: 10, weight: .medium)).foregroundStyle(Theme.text2)
                        .padding(.horizontal, 5).padding(.vertical, 1)
                        .background(RoundedRectangle(cornerRadius: 4).fill(Theme.card))
                }
                Spacer()
                Button(open ? "收起" : "展开") {
                    withAnimation(Theme.animation) {
                        if open { openNotes.remove(n.date) } else { openNotes.insert(n.date) }
                    }
                }
                .buttonStyle(.plain).font(Theme.caption).foregroundStyle(Theme.accent)
            }
            Text(n.text).font(Theme.caption).foregroundStyle(Theme.text2).lineSpacing(2)
                .lineLimit(open ? nil : 2)
                .fixedSize(horizontal: false, vertical: true)
                .textSelection(.enabled)
        }
        .padding(10)
        .frame(maxWidth: .infinity, alignment: .leading)
        .background(RoundedRectangle(cornerRadius: Theme.rSmall).fill(Theme.fieldBG))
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
                let effects = try? await app.api.cutEffects(id)
                let count = effects?.count ?? 0, notes = effects?.notes ?? []
                app.notify(notes.isEmpty ? .success : .warning,
                           count > 0 ? String(localized: "已发送到 Final Cut Pro（含 \(count) 处特效）")
                                     : String(localized: "已发送到 Final Cut Pro"),
                           notes.joined(separator: "\n"))
            } catch {
                app.report(error, String(localized: "发送到 Final Cut Pro 失败"))
            }
        }
    }

    /// Total length against the target. The director's notes live in the notes
    /// panel now; *legacyNote* is an older plan's combined note, shown here while
    /// that panel is closed.
    private func summary(_ p: CutPlan, legacyNote: String) -> some View {
        var s = String(localized: "总时长：\(Fmt.clock(p.total_s))")
        if let lo = p.target_min_s, let hi = p.target_max_s {
            let mark = p.within_target ? " ✓" : " ⚠️"
            s += String(localized: "（目标 \(Fmt.clock(lo))–\(Fmt.clock(hi))\(mark)）")
            if !p.within_target { s += String(localized: " （该范围内素材有限，已尽量贴近）") }
        }
        return VStack(alignment: .leading, spacing: 0) {
            Rectangle().fill(Theme.divider).frame(height: 1).padding(.bottom, 12)
            Text(s).font(.system(size: 13, weight: .medium))
                .foregroundStyle(p.within_target ? Theme.text2 : Theme.error)
            if !legacyNote.isEmpty {
                Text(legacyNote).font(Theme.caption).foregroundStyle(Theme.text2).textSelection(.enabled)
                    .fixedSize(horizontal: false, vertical: true).padding(.top, 6)
            }
        }
    }
}

/// Date chips that jump to a day. When they don't all fit, arrows show which
/// way there is more and step through them.
private struct DayStrip: View {
    let days: [String]
    let jump: (String) -> Void
    @State private var width: CGFloat = 0       // the whole strip, arrows included
    @State private var viewport: CGFloat = 0    // the scrolling part
    @State private var content = CGRect.zero    // the chips, in viewport coordinates

    var body: some View {
        // Both arrow slots appear together, so the chips don't shift while scrolling.
        let overflows = content.width > width + 0.5
        ScrollViewReader { proxy in
            HStack(spacing: 2) {
                if overflows {
                    arrow("chevron.left", String(localized: "查看更早的日期"), shown: content.minX < -0.5) {
                        step(-1, proxy)
                    }
                }
                ScrollView(.horizontal, showsIndicators: false) {
                    HStack(spacing: 4) {
                        ForEach(days, id: \.self) { d in
                            Button(String(d.dropFirst(5)).replacingOccurrences(of: "-", with: "/")) { jump(d) }
                                .buttonStyle(.ghost)
                                .help(String(localized: "跳到 \(Fmt.day(d))"))
                        }
                    }
                    .onGeometryChange(for: CGRect.self) { $0.frame(in: .scrollView) } action: { content = $0 }
                }
                .onGeometryChange(for: CGFloat.self) { $0.size.width } action: { viewport = $0 }
                if overflows {
                    arrow("chevron.right", String(localized: "查看更晚的日期"), shown: content.maxX > viewport + 0.5) {
                        step(1, proxy)
                    }
                }
            }
        }
        .onGeometryChange(for: CGFloat.self) { $0.size.width } action: { width = $0 }
        .fixedSize(horizontal: false, vertical: true)
    }

    private func arrow(_ icon: String, _ label: String, shown: Bool, action: @escaping () -> Void) -> some View {
        IconButton(icon: icon, help: label, size: 22, action: action)
            .accessibilityLabel(label)
            .opacity(shown ? 1 : 0)
            .disabled(!shown)
            .accessibilityHidden(!shown)
    }

    /// Scroll up to three dates (fewer when fewer fit). Chips are equally wide.
    private func step(_ direction: Int, _ proxy: ScrollViewProxy) {
        guard !days.isEmpty, content.width > 0 else { return }
        let chip = content.width / CGFloat(days.count)
        let first = Int((-content.minX / chip).rounded())
        let count = max(1, min(3, Int(viewport / chip)))
        let target = min(max(first + direction * count, 0), days.count - 1)
        withAnimation(Theme.animation) { proxy.scrollTo(days[target], anchor: .leading) }
    }
}

private struct ShotRow: View {
    @Environment(AppState.self) private var app
    let index: Int
    let shot: CutShot
    var host: Int?  // set → a cover laid over that shot number
    var effects: [CutEffectItem] = []
    var showChapter = true
    @State private var hovering = false

    var body: some View {
        HStack(alignment: .top, spacing: 12) {
            Text("\(index)").font(.system(size: 11).monospacedDigit()).foregroundStyle(Theme.text3)
                .frame(width: 22, alignment: .trailing).padding(.top, 2)
            thumb
            VStack(alignment: .leading, spacing: 4) {
                // One line when it fits; otherwise whole items wrap, never their text.
                ViewThatFits(in: .horizontal) {
                    HStack(spacing: 6) {
                        tags
                        chapterTag
                        Spacer(minLength: 8)
                        fileName
                    }
                    FlowLayout(spacing: 6) {
                        tags
                        chapterTag
                        fileName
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
                if !effects.isEmpty {
                    FlowLayout(spacing: 6) { ForEach(effects) { EffectTag(effect: $0) } }
                        .textSelection(.disabled)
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

    /// Roll, cover badge, timecode and length.
    @ViewBuilder private var tags: some View {
        Text(shot.roll == "a" ? "A-roll" : shot.roll == "b" ? "B-roll" : shot.roll == "photo" ? String(localized: "照片") : shot.roll)
            .font(.system(size: 10, weight: .semibold))
            .foregroundStyle(shot.roll == "a" ? Theme.rollA : shot.roll == "b" ? Theme.rollB : Theme.rollPhoto)
            .fixedSize()
        if let host {
            Text("覆盖 #\(host)").font(.system(size: 10, weight: .medium)).foregroundStyle(Theme.text2)
                .padding(.horizontal, 5).padding(.vertical, 1)
                .background(RoundedRectangle(cornerRadius: 4).fill(Theme.fieldBG))
                .fixedSize()
        }
        Text("\(tc(shot.in_s)) – \(tc(shot.out_s))")
            .font(.system(size: 11, weight: .medium).monospaced()).foregroundStyle(Theme.text2)
            .fixedSize()
        Text("· \(Fmt.clock(max(0, shot.out_s - shot.in_s)))")
            .font(.system(size: 11).monospacedDigit()).foregroundStyle(Theme.text3)
            .fixedSize()
    }

    @ViewBuilder private var chapterTag: some View {
        if showChapter, !shot.chapter.isEmpty, shot.chapter != shot.clip_date {
            Text(shot.chapter).font(.system(size: 10)).foregroundStyle(Theme.text2).lineLimit(1)
                .padding(.horizontal, 5).padding(.vertical, 1)
                .background(RoundedRectangle(cornerRadius: 4).fill(Theme.fieldBG))
        }
    }

    @ViewBuilder private var fileName: some View {
        if !shot.clip_label.isEmpty {
            Text(shot.clip_label).font(.system(size: 10).monospaced()).foregroundStyle(Theme.text3).lineLimit(1)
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

/// An effect on a shot: its name, when it starts in the finished video and its
/// caption. A click plays the preview, where it can be deleted.
private struct EffectTag: View {
    @Environment(AppState.self) private var app
    let effect: CutEffectItem
    @State private var deleting = false

    /// Without the "(1–4 words)" hints some names carry for the model.
    private var name: String {
        let full = EffectText.name(effect.name, source: effect.source)
        let short = full.prefix { $0 != "（" && $0 != "(" }.trimmingCharacters(in: .whitespaces)
        return short.isEmpty ? full : short
    }
    private var details: String {
        [Fmt.clock(effect.timeline_s.rounded(.down)), effect.text].filter { !$0.isEmpty }.joined(separator: " · ")
    }

    var body: some View {
        let m = app.cut
        Button { m.openEffect = effect.key } label: {
            Label("\(name) · \(details)", systemImage: "wand.and.stars")
                .font(.system(size: 11, weight: .medium)).foregroundStyle(Theme.accent).lineLimit(1)
                .padding(.horizontal, 8).padding(.vertical, 3)
                .background(Capsule().fill(Theme.accentLight))
        }
        .buttonStyle(.plain)
        .help("播放特效预览")
        .popover(isPresented: Binding(get: { m.openEffect == effect.key }, set: { if !$0, m.openEffect == effect.key { m.openEffect = nil } })) {
            preview
        }
    }

    private var preview: some View {
        VStack(alignment: .leading, spacing: 10) {
            Group {
                if let path = effect.preview { LoopingVideo(url: URL(fileURLWithPath: path)) }
                else {
                    Text("预览文件不见了").font(Theme.caption).foregroundStyle(Theme.text3)
                        .frame(maxWidth: .infinity, maxHeight: .infinity).background(Theme.thumbBG)
                }
            }
            .frame(width: 360, height: 202)
            .clipShape(RoundedRectangle(cornerRadius: Theme.rSmall))
            HStack(spacing: 8) {
                VStack(alignment: .leading, spacing: 2) {
                    Text(name).font(.system(size: 13, weight: .semibold)).foregroundStyle(Theme.text).lineLimit(1)
                    Text(details).font(Theme.caption).foregroundStyle(Theme.text2).lineLimit(1)
                }
                Spacer(minLength: 8)
                Button { delete() } label: { Label("删除特效", systemImage: "trash") }
                    .buttonStyle(.ghost).disabled(deleting || app.cut.busy).fixedSize()
                    .help(app.cut.busy ? "生成完成后才能删除" : "删除后不会再自动加回来")
            }
        }
        .padding(12)
        .frame(width: 384)
    }

    private func delete() {
        deleting = true
        Task {
            defer { deleting = false }
            do { try await app.cut.deleteEffect(effect.key, app.api) } catch {
                app.report(error, String(localized: "删除特效失败"))
            }
        }
    }
}
