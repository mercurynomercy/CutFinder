import AppKit
import SwiftUI
import UniformTypeIdentifiers

/// Cut Assistance: conversations | chat | the Final Cut Pro project and what was changed in it.
///
/// Wide windows show all three columns; at normal width the conversation list
/// starts hidden.
struct CutplanView: View {
    @Environment(AppState.self) private var app
    /// Content width (window minus the icon rail) from which the conversations are shown.
    static let wideWidth: CGFloat = 1200

    var body: some View {
        @Bindable var app = app
        let m = app.cut
        GeometryReader { geo in
            let sessions = m.showSessions ?? (geo.size.width >= Self.wideWidth)
            HStack(spacing: 0) {
                if sessions {
                    SessionList()
                        .frame(width: 220)
                        .background(Theme.panelBG)
                        .transition(.move(edge: .leading).combined(with: .opacity))
                    Rectangle().fill(Theme.divider).frame(width: 1)
                }
                ChatPanel(showSettings: $app.showCutSettings, sessionsShown: sessions)
                    .frame(minWidth: 360, maxWidth: .infinity)
                Rectangle().fill(Theme.divider).frame(width: 1)
                ProjectPanel()
                    .frame(width: 340)
            }
            .animation(Theme.animation, value: sessions)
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
                Text("剪辑助手").font(Theme.title).foregroundStyle(Theme.text)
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
        } message: { _ in Text("对话和修改记录会被删除，无法恢复。Final Cut Pro 里的项目不受影响。") }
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
    @State private var pictures: [Data] = []        // JPEG, to be sent with the message
    @State private var dropping = false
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
                            Text(hasProject
                                 ? "说出时间和想要的改动，比如“1:30–1:46 加个特效”“删掉 2:10 到 2:15”。剪辑会先列出清单，你确认后才动手。"
                                 : "在右边选好 Final Cut Pro 资源库，然后描述你想要的粗剪；或者直接选一个已有项目来加特效。")
                                .font(Theme.body).foregroundStyle(Theme.text3)
                                .multilineTextAlignment(.center)
                                .frame(maxWidth: 300).frame(maxWidth: .infinity).padding(.top, 160)
                        }
                        ForEach(items) { item in
                            switch item {
                            case .message(_, let msg, let carriesNotes):
                                VStack(alignment: .leading, spacing: 6) {
                                    Bubble(msg: msg)
                                    if carriesNotes, let plan = m.plan { DirectorNotes(plan: plan) }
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
                // A conversation opens at its latest message and stays there while it grows.
                .defaultScrollAnchor(.bottom)
                .id(m.activeID)
                .onChange(of: m.messages.count) { withAnimation { proxy.scrollTo("bottom") } }
                .onChange(of: m.events.count) { if m.busy { proxy.scrollTo("bottom") } }
            }
            Rectangle().fill(Theme.divider).frame(height: 1)
            composer
        }
        .background(Theme.mainBG)
    }

    private var hasProject: Bool { !(app.cut.target?.project ?? "").isEmpty }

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
            if m.busy {
                HStack(spacing: 5) {
                    ProgressView().controlSize(.mini)
                    Text(m.reasons.map { String(localized: "初剪已完成，正在写理由 · \($0.done)/\($0.total)") }
                         ?? m.dayIndex.flatMap { i in m.dayTotal.map { String(localized: "生成中 · 第 \(i)/\($0) 天") } }
                         ?? String(localized: "生成中…"))
                        .font(.system(size: 11, weight: .semibold).monospacedDigit())
                }
                .foregroundStyle(Theme.accent)
                .padding(.horizontal, 8).padding(.vertical, 3)
                .background(Capsule().fill(Theme.accentLight))
                .fixedSize()
            }
            Spacer()
        }
        .padding(.horizontal, 14).frame(height: 56)
    }

    /// Messages with each turn's trace slotted in: after the user message that
    /// started the turn, before the reply.
    private var timeline: [ChatItem] {
        let m = app.cut
        let byTurn = Dictionary(grouping: m.events, by: \.turn)
        // The notes go below the reply to the turn that made the current rough cut.
        let cutTurn = m.events.last { $0.kind.hasPrefix("day") || $0.kind.hasPrefix("critic") }?.turn
        let lastAssistant = m.messages.lastIndex { $0.role == "assistant" }
        var notesShown = m.busy || m.plan == nil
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
            let carriesNotes = !notesShown && msg.role == "assistant" && (cutTurn.map { $0 == turn } ?? (i == lastAssistant))
            if carriesNotes { notesShown = true }
            out.append(.message(index: i, msg: msg, carriesNotes: carriesNotes))
        }
        flush()
        return out
    }

    @ViewBuilder private func pendingOptions(_ p: CutPending) -> some View {
        if let fields = p.fields, !fields.isEmpty {
            QuestionCard(fields: fields) { send($0) }.id(p)
        } else if let edits = p.edits, !edits.isEmpty, let id = app.cut.activeID {
            EditListCard(edits: edits, options: p.options, preview: { try await app.api.previewCut(id, $0) }) { send($0) }.id(p)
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
            if !pictures.isEmpty {
                HStack(spacing: 8) {
                    ForEach(Array(pictures.enumerated()), id: \.offset) { i, data in
                        if let image = NSImage(data: data) {
                            Image(nsImage: image).resizable().scaledToFill()
                                .frame(width: 72, height: 48).clipShape(RoundedRectangle(cornerRadius: 6))
                                .overlay(alignment: .topTrailing) {
                                    Button { pictures.remove(at: i) } label: {
                                        Image(systemName: "xmark.circle.fill").foregroundStyle(.white, .black.opacity(0.6))
                                    }
                                    .buttonStyle(.plain).padding(2)
                                    .accessibilityLabel("移除图片")
                                }
                        }
                    }
                }
            }
            TextField(hasProject ? "想改什么？例如：1:30–1:46 加个特效，或者删掉 2:10 到 2:15" : "想剪什么？例如：帮我剪一条 vlog（没说的信息我会问你）",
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
                    Label("助手设置", systemImage: "slider.horizontal.3")
                }
                .buttonStyle(.ghost)
                Menu {
                    Button("选择图片…") { for url in Panels.chooseImages() { attach(NSImage(contentsOf: url)) } }
                    Button("粘贴剪贴板里的图片") { attach(NSImage(pasteboard: .general)) }
                } label: { Label("图片", systemImage: "photo") }
                    .menuStyle(.button).buttonStyle(.ghost).fixedSize()
                    .help("发一张想要的特效的截图，也可以直接把图片拖进来")
                    .disabled(pictures.count >= 4)
                Button { app.showMemory = true } label: { Label("记忆", systemImage: "brain") }
                    .buttonStyle(.ghost)
                Spacer()
                Text("⌘↩ 发送").font(Theme.caption).foregroundStyle(Theme.text3)
                Button("发送") { send(input) }
                    .buttonStyle(.primary)
                    .disabled(input.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty && pictures.isEmpty)
            }
        }
        .padding(12)
        .background(dropping ? Theme.accentLight : Theme.panelBG)
        .onDrop(of: [.image], isTargeted: $dropping) { items in
            for item in items {
                _ = item.loadDataRepresentation(for: .image) { data, _ in
                    guard let data else { return }
                    Task { @MainActor in attach(NSImage(data: data)) }
                }
            }
            return true
        }
    }

    /// Shrinks the picture to what the model can use.
    private func attach(_ image: NSImage?) {
        guard let image, let cg = image.cgImage(forProposedRect: nil, context: nil, hints: nil) else {
            app.notify(.warning, String(localized: "没有找到可用的图片"))
            return
        }
        guard pictures.count < 4 else { return }
        let scale = min(1, 1600 / CGFloat(max(cg.width, cg.height)))
        let w = Int(CGFloat(cg.width) * scale), h = Int(CGFloat(cg.height) * scale)
        guard let context = CGContext(data: nil, width: w, height: h, bitsPerComponent: 8, bytesPerRow: 0,
                                      space: CGColorSpaceCreateDeviceRGB(), bitmapInfo: CGImageAlphaInfo.noneSkipLast.rawValue)
        else { return }
        context.draw(cg, in: CGRect(x: 0, y: 0, width: w, height: h))
        guard let small = context.makeImage(),
              let jpeg = NSBitmapImageRep(cgImage: small).representation(using: .jpeg, properties: [.compressionFactor: 0.85])
        else { return }
        pictures.append(jpeg)
    }

    private func send(_ text: String) {
        let t = text
        let sent = t == input ? pictures : []
        if t == input { input = ""; pictures = [] }
        Task {
            do { try await app.cut.send(t, pictures: sent, app.api) } catch {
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
                ForEach(msg.images ?? [], id: \.self) { path in
                    if let image = NSImage(contentsOfFile: path) {
                        Image(nsImage: image).resizable().scaledToFit()
                            .frame(maxWidth: 240, maxHeight: 160)
                            .clipShape(RoundedRectangle(cornerRadius: Theme.rSmall))
                    }
                }
                if !msg.content.isEmpty {
                    Text(msg.content)
                        .font(Theme.body).foregroundStyle(user ? .white : Theme.text)
                        .textSelection(.enabled)
                        .padding(.horizontal, 12).padding(.vertical, 9)
                        .background(
                            UnevenRoundedRectangle(topLeadingRadius: 12, bottomLeadingRadius: user ? 12 : 3,
                                                   bottomTrailingRadius: user ? 3 : 12, topTrailingRadius: 12)
                                .fill(user ? Theme.accent : Theme.fieldBG))
                        .opacity(msg.queued == true ? 0.55 : 1)
                }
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
    case message(index: Int, msg: CutMessage, carriesNotes: Bool)
    case trace(turn: Int, events: [CutEvent], running: Bool)

    var id: String {
        switch self {
        case .message(let i, _, _): "m\(i)"
        case .trace(let t, _, _): "t\(t)"
        }
    }
}
