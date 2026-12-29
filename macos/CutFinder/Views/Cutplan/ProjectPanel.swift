import SwiftUI

/// Right column: which Final Cut Pro project the conversation works on, and what
/// was changed in it.
struct ProjectPanel: View {
    @Environment(AppState.self) private var app
    @State private var newEvent = ""
    @State private var namingEvent = false

    private var m: CutplanModel { app.cut }

    var body: some View {
        VStack(spacing: 0) {
            HStack {
                Text("Final Cut Pro").font(Theme.title).foregroundStyle(Theme.text)
                Spacer()
                if m.readingLibrary {
                    ProgressView().controlSize(.small)
                } else if m.target != nil {
                    IconButton(icon: "arrow.clockwise", help: String(localized: "重新读取资源库")) { read() }
                }
            }
            .padding(.horizontal, 16).frame(height: 56)
            Rectangle().fill(Theme.divider).frame(height: 1)
            ScrollView {
                VStack(alignment: .leading, spacing: 20) {
                    choice
                    if let t = m.target, t.project.isEmpty, let plan = m.plan, !plan.shots.isEmpty { sendButton }
                    history
                }
                .padding(16)
                .frame(maxWidth: .infinity, alignment: .leading)
            }
        }
        .background(Theme.panelBG)
        .task(id: m.target?.library) { if m.target != nil { read() } }
        .alert("新事件", isPresented: $namingEvent) {
            TextField("事件名称", text: $newEvent)
            Button("取消", role: .cancel) {}
            Button("好") {
                let name = newEvent.trimmingCharacters(in: .whitespacesAndNewlines)
                if !name.isEmpty { change { $0.event = name; $0.project = "" } }
            }
        } message: { Text("发送粗剪时会在资源库里建立这个事件。") }
    }

    // MARK: Library, event, project

    private var choice: some View {
        VStack(alignment: .leading, spacing: 12) {
            VStack(alignment: .leading, spacing: 6) {
                FieldLabel(title: String(localized: "资源库"))
                Button { chooseLibrary() } label: {
                    Label(m.target.map { libraryName($0.library) } ?? String(localized: "选择资源库…"), systemImage: "building.columns")
                        .lineLimit(1).truncationMode(.middle)
                        .frame(maxWidth: .infinity, alignment: .leading)
                }
                .buttonStyle(.ghost)
                .help(m.target?.library ?? "")
            }
            if let t = m.target {
                VStack(alignment: .leading, spacing: 6) {
                    FieldLabel(title: String(localized: "事件"))
                    Menu(t.event.isEmpty ? String(localized: "选择事件") : t.event) {
                        ForEach(events, id: \.self) { e in
                            Button(e) { change { $0.event = e; $0.project = "" } }
                        }
                        Divider()
                        Button("新事件…") { newEvent = ""; namingEvent = true }
                    }
                }
                VStack(alignment: .leading, spacing: 6) {
                    FieldLabel(title: String(localized: "项目"))
                    Menu {
                        ForEach(projects, id: \.self) { p in
                            Button(p) { change { $0.project = p } }
                        }
                        Divider()
                        Button("不选项目，生成新的粗剪") { change { $0.project = "" } }
                    } label: {
                        // The version is at the end of the name.
                        Text(t.project.isEmpty ? String(localized: "还没有（先生成粗剪）") : t.project).truncationMode(.middle)
                    }
                    .help(t.project)
                    Text(t.project.isEmpty ? "粗剪生成后会作为新项目送进这个事件。"
                                           : "每次修改都生成一个新项目，原来的不动。你在 Final Cut Pro 里手动改过的内容会保留。")
                        .font(Theme.caption).foregroundStyle(Theme.text3)
                        .fixedSize(horizontal: false, vertical: true)
                }
            }
        }
        .disabled((m.busy && m.reasons == nil) || m.sending)
    }

    private var events: [String] {
        let known = m.finalCut?.events ?? []
        let mine = m.target?.event ?? ""
        return mine.isEmpty || known.contains(mine) ? known : known + [mine]
    }

    /// The event's projects, newest first; one just made may not have been read yet.
    private var projects: [String] {
        let known = (m.finalCut?.projects ?? []).filter { $0.event == m.target?.event }.map(\.name)
        let mine = m.target?.project ?? ""
        return mine.isEmpty || known.contains(mine) ? known : [mine] + known
    }

    private func libraryName(_ path: String) -> String {
        URL(fileURLWithPath: path).deletingPathExtension().lastPathComponent
    }

    private func chooseLibrary() {
        guard let url = Panels.chooseFinalCutLibrary() else { return }
        var t = CutTarget(library: url.path, event: "", project: "")
        Task {
            do {
                try await m.readLibrary(t.library, app.api)
                t.event = m.finalCut?.events.first ?? ""
                try await m.setTarget(t, app.api)
            } catch { app.report(error, String(localized: "读取资源库失败")) }
        }
    }

    private func change(_ edit: (inout CutTarget) -> Void) {
        guard var t = m.target else { return }
        edit(&t)
        Task {
            do { try await m.setTarget(t, app.api) } catch { app.report(error, String(localized: "没有保存选择")) }
        }
    }

    private func read() {
        guard let library = m.target?.library, !m.readingLibrary else { return }
        Task {
            do { try await m.readLibrary(library, app.api) } catch { app.report(error, String(localized: "读取资源库失败")) }
        }
    }

    // MARK: Rough cut

    private var sendButton: some View {
        Button { Task { await app.sendRoughCut() } } label: {
            Label(m.sending ? "正在发送…" : "把粗剪发送到 Final Cut Pro", systemImage: "film.stack").frame(maxWidth: .infinity)
        }
        .buttonStyle(.primary)
        .disabled(m.sending || m.busy || (m.target?.event ?? "").isEmpty)
    }

    // MARK: History

    @ViewBuilder private var history: some View {
        if !m.edits.isEmpty {
            VStack(alignment: .leading, spacing: 8) {
                FieldLabel(title: String(localized: "修改记录"), trailing: "\(m.edits.count)")
                ForEach(m.edits.reversed()) { edit in card(edit) }
            }
        }
    }

    private func card(_ edit: AssistEdit) -> some View {
        VStack(alignment: .leading, spacing: 6) {
            HStack(alignment: .firstTextBaseline, spacing: 6) {
                Text(edit.to_project).font(.system(size: 12, weight: .semibold)).foregroundStyle(Theme.text)
                    .fixedSize(horizontal: false, vertical: true)
                Spacer(minLength: 4)
                if edit.to_project == m.target?.project {
                    Text("当前").font(.system(size: 10, weight: .medium)).foregroundStyle(Theme.accent)
                        .padding(.horizontal, 5).padding(.vertical, 1)
                        .background(RoundedRectangle(cornerRadius: 4).fill(Theme.accentLight))
                }
            }
            ForEach(edit.cuts ?? [], id: \.self) { cut in
                HStack(alignment: .firstTextBaseline, spacing: 6) {
                    Image(systemName: cut.op == "move" ? "arrow.left.arrow.right" : "scissors")
                        .font(.system(size: 11)).foregroundStyle(Theme.accent)
                    Text(cut.label).font(.system(size: 12)).foregroundStyle(Theme.text)
                        .fixedSize(horizontal: false, vertical: true)
                }
            }
            ForEach(edit.removed, id: \.self) { row($0, "minus.circle", Theme.text3) }
            ForEach(edit.changed ?? [], id: \.self) { row($0, "slider.horizontal.3", Theme.accent) }
            ForEach(edit.added, id: \.self) { row($0, "plus.circle.fill", Theme.success) }
            ForEach(edit.warnings, id: \.self) { w in
                Text(w).font(Theme.caption).foregroundStyle(Theme.warning).fixedSize(horizontal: false, vertical: true)
            }
            Text(Fmt.dateTime(edit.created_at)).font(Theme.caption).foregroundStyle(Theme.text3)
        }
        .textSelection(.enabled)
        .padding(10).frame(maxWidth: .infinity, alignment: .leading)
        .background(RoundedRectangle(cornerRadius: Theme.rSmall).fill(Theme.card))
        .overlay(RoundedRectangle(cornerRadius: Theme.rSmall).strokeBorder(Theme.cardBorder))
    }

    private func row(_ e: EditedEffect, _ icon: String, _ color: Color) -> some View {
        HStack(alignment: .firstTextBaseline, spacing: 6) {
            Image(systemName: icon).font(.system(size: 11)).foregroundStyle(color)
            Text(Fmt.clock(e.start_s.rounded(.down))).font(.system(size: 11, weight: .medium).monospacedDigit()).foregroundStyle(Theme.text2)
            Text(e.label).font(.system(size: 12)).foregroundStyle(Theme.text)
        }
    }
}

extension AppState {
    /// Adds the rough cut to the chosen event as a new project.
    func sendRoughCut() async {
        guard !cut.sending else { return }
        cut.sending = true
        defer { cut.sending = false }
        do {
            guard let sent = try await cut.sendCut(api) else { return }
            let missing = sent.lost.isEmpty ? [] : [String(localized: "Final Cut Pro 没有接收：\(sent.lost.joined(separator: "、"))")]
            let notes = sent.notes + missing
            notify(notes.isEmpty ? .success : .warning, String(localized: "已发送到 Final Cut Pro：\(sent.project)"),
                   notes.joined(separator: "\n"))
        } catch { report(error, String(localized: "发送到 Final Cut Pro 失败")) }
    }

    func writeReasons() async {
        do { try await cut.run(api) { try await self.api.writeReasons($0) } } catch { report(error, String(localized: "没有开始写理由")) }
    }

    func insertAdded() async {
        do { try await cut.run(api) { try await self.api.insertAdded($0) } } catch { report(error, String(localized: "没有开始插入")) }
    }

    func setAddedBack(_ clip: UnusedClip, _ on: Bool) async {
        do { try await cut.setAddedBack(clip.clip_id, on, api) } catch { report(error, String(localized: "没有改成初剪")) }
    }
}
