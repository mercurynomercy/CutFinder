import SwiftUI

/// What the assistant remembers: every entry can be changed or deleted.
struct MemorySheet: View {
    @Environment(AppState.self) private var app
    @Environment(\.dismiss) private var dismiss
    @State private var entries: [MemoryEntry] = []
    @State private var saved: [MemoryEntry] = []
    @State private var draft = ""
    @State private var loaded = false

    var body: some View {
        VStack(alignment: .leading, spacing: 0) {
            Text("记忆").font(Theme.title).padding(.horizontal, 20).frame(height: 52)
            Divider()
            ScrollView {
                VStack(alignment: .leading, spacing: 8) {
                    Text("剪辑助手每次动手前都会先看这些。在对话里说“记住：……”或“以后……”就会加到这里。只存在这台 Mac 上。")
                        .font(Theme.caption).foregroundStyle(Theme.text3)
                        .fixedSize(horizontal: false, vertical: true)
                    if loaded, entries.isEmpty {
                        Text("还没有记住任何内容").font(Theme.body).foregroundStyle(Theme.text3)
                            .frame(maxWidth: .infinity).padding(.vertical, 40)
                    }
                    ForEach($entries) { $entry in row($entry) }
                }
                .padding(20)
            }
            Divider()
            HStack(spacing: 8) {
                TextField("例如：我的 vlog 一般 3–5 分钟，不喜欢震屏", text: $draft)
                    .textFieldStyle(.roundedBorder)
                    .onSubmit { add() }
                Button("添加") { add() }.disabled(blank(draft))
                Button("完成") { dismiss() }.buttonStyle(.primary).keyboardShortcut(.defaultAction)
            }
            .padding(14)
        }
        .frame(width: 560, height: 480)
        .task { await run { entries = try await app.api.memory(); saved = entries; loaded = true } }
    }

    private func row(_ entry: Binding<MemoryEntry>) -> some View {
        let e = entry.wrappedValue
        let changed = saved.first { $0.id == e.id }?.text != e.text
        return HStack(alignment: .firstTextBaseline, spacing: 8) {
            TextField("", text: entry.text, axis: .vertical)
                .textFieldStyle(.plain).font(Theme.body).lineLimit(1...5)
            if changed {
                Button("保存") {
                    Task { await run { try await app.api.changeMemory(e.id, text: e.text); saved = entries } }
                }
                .buttonStyle(.ghost).disabled(blank(e.text))
            }
            IconButton(icon: "trash", help: String(localized: "删除")) {
                Task {
                    await run {
                        try await app.api.deleteMemory(e.id)
                        entries.removeAll { $0.id == e.id }; saved.removeAll { $0.id == e.id }
                    }
                }
            }
        }
        .padding(.horizontal, 12).padding(.vertical, 6)
        .background(RoundedRectangle(cornerRadius: Theme.rSmall).fill(Theme.fieldBG))
    }

    private func add() {
        let text = draft
        guard !blank(text) else { return }
        Task {
            await run {
                let entry = try await app.api.addMemory(text)
                if !entries.contains(where: { $0.id == entry.id }) { entries.append(entry); saved.append(entry) }
                draft = ""
            }
        }
    }

    private func blank(_ s: String) -> Bool { s.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty }

    private func run(_ work: () async throws -> Void) async {
        do { try await work() } catch { app.report(error) }
    }
}
