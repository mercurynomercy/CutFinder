import AppKit
import SwiftUI

/// Below the reply that made the rough cut: its length, what the user has to act
/// on, and how each day was cut.
struct DirectorNotes: View {
    @Environment(AppState.self) private var app
    let plan: CutPlan
    @State private var playing: Playing?

    private struct Playing: Identifiable {
        let name: String
        let path: String
        var kept: SameClip?
        var id: String { path }
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 8) {
            HStack(spacing: 6) {
                TagChip(name: String(localized: "\(plan.shots.count) 个镜头 · \(Fmt.clock(plan.total_s))") + target)
                Button { copyMarkdown() } label: { Label("拷贝 Markdown", systemImage: "doc.on.doc") }
                    .buttonStyle(.ghost)
            }
            ForEach(plan.failed_days ?? [], id: \.date) { f in
                warning(String(localized: "\(Fmt.day(f.date)) 生成失败：\(f.reason)"), Theme.error)
            }
            ForEach(Array(plan.todoItems.enumerated()), id: \.offset) { _, item in
                warning("\(Fmt.day(item.date)) · \(item.text)", Theme.warning)
            }
            ForEach(days, id: \.self) { dayCard($0) }
            if let n = plan.added?.count, n > 0 { addedBar(n) }
            if (plan.day_notes ?? []).isEmpty, !plan.note.isEmpty {
                // Plans made before per-day notes kept one combined note.
                Text(plan.note).font(.system(size: 12)).foregroundStyle(Theme.text2)
                    .textSelection(.enabled).fixedSize(horizontal: false, vertical: true)
            }
        }
        .frame(maxWidth: 560, alignment: .leading)
        .task(id: app.cut.busy ? nil : plan) { if !app.cut.busy { await app.cut.loadUnused(app.api) } }
        .sheet(item: $playing) { clip in
            VStack(spacing: 10) {
                HStack {
                    if let kept = clip.kept {
                        Text("\(clip.name)（没用上）和 \(kept.name)（留用）").font(Theme.title).foregroundStyle(Theme.text)
                    } else {
                        Text(verbatim: clip.name).font(Theme.title).foregroundStyle(Theme.text)
                    }
                    Spacer()
                    Button("关闭") { playing = nil }.buttonStyle(.ghost).keyboardShortcut(.cancelAction)
                }
                if let kept = clip.kept {
                    HStack(spacing: 10) {
                        CutPlayer(url: URL(fileURLWithPath: clip.path)).frame(width: 480, height: 270)
                        CutPlayer(url: URL(fileURLWithPath: kept.path), start: kept.start_s, plays: false).frame(width: 480, height: 270)
                    }
                } else {
                    CutPlayer(url: URL(fileURLWithPath: clip.path)).frame(width: 720, height: 405)
                }
            }
            .padding(16)
        }
    }

    /// Days with a note or with narration that was left out.
    private var days: [String] {
        let noted = (plan.day_notes ?? []).filter { !$0.text.isEmpty }.map(\.date)
        return Set(noted + app.cut.unused.filter { !$0.clips.isEmpty }.map(\.date)).sorted()
    }

    private func play(_ name: String, _ path: String, kept: SameClip? = nil) {
        for (name, path) in [(name, path)] + (kept.map { [($0.name, $0.path)] } ?? [])
        where !FileManager.default.fileExists(atPath: path) {
            return app.notify(.error, String(localized: "找不到 \(name) 的视频文件"))
        }
        playing = Playing(name: name, path: path, kept: kept)
    }

    /// The rough cut has clips the user put back; Final Cut Pro has not.
    private func addedBar(_ count: Int) -> some View {
        VStack(alignment: .leading, spacing: 6) {
            HStack {
                Text("已加回 \(count) 条，其他镜头不变").font(.system(size: 12, weight: .medium)).foregroundStyle(Theme.text)
                Spacer()
                if project.isEmpty {
                    sendButton("送进 Final Cut Pro").buttonStyle(.primary)
                } else {
                    sendButton("做成新项目").buttonStyle(.ghost)
                    Button("插进当前项目") { Task { await app.insertAdded() } }
                        .buttonStyle(.primary)
                        .disabled(app.cut.sending || app.cut.busy || app.cut.pending != nil)
                }
            }
            Text(what)
                .font(Theme.caption).foregroundStyle(Theme.text3).fixedSize(horizontal: false, vertical: true)
        }
        .padding(12)
        .background(RoundedRectangle(cornerRadius: Theme.rSmall).fill(Theme.fieldBG))
    }

    private var project: String { app.cut.target?.project ?? "" }

    private func sendButton(_ title: LocalizedStringKey) -> some View {
        Button(app.cut.sending ? "正在发送…" : title) { Task { await app.sendRoughCut() } }
            .disabled(app.cut.sending || app.cut.busy || (app.cut.target?.event ?? "").isEmpty)
    }

    private var what: LocalizedStringKey {
        if (app.cut.target?.event ?? "").isEmpty { return "先在右边选好资源库和事件。" }
        if project.isEmpty { return "会生成新项目，原来的项目不动。新项目不带你在 Final Cut Pro 或剪辑助手里做过的改动。" }
        return "插进当前项目：保留你在“\(project)”里做过的改动，先列出位置给你确认，再存成新版本。做成新项目：按初剪重新生成，不带这些改动。"
    }

    private var target: String {
        guard let lo = plan.target_min_s, let hi = plan.target_max_s else { return "" }
        return " · " + String(localized: "目标 \(Fmt.clock(lo))–\(Fmt.clock(hi))") + (plan.within_target ? " ✓" : " ⚠️")
    }

    private func copyMarkdown() {
        NSPasteboard.general.clearContents()
        NSPasteboard.general.setString(plan.markdown, forType: .string)
        app.notify(.success, String(localized: "已拷贝 Markdown 分镜表"))
    }

    private func warning(_ text: String, _ color: Color) -> some View {
        Label { Text(text).fixedSize(horizontal: false, vertical: true) } icon: {
            Image(systemName: "exclamationmark.triangle.fill").foregroundStyle(color)
        }
        .font(.system(size: 12)).foregroundStyle(Theme.text)
        .textSelection(.enabled)
        .padding(10).frame(maxWidth: .infinity, alignment: .leading)
        .background(RoundedRectangle(cornerRadius: Theme.rSmall).fill(color.opacity(0.08)))
    }

    private func dayCard(_ date: String) -> some View {
        let open = app.cut.openDays.contains(date)
        let note = plan.day_notes?.first { $0.date == date }
        let unused = app.cut.unused.first { $0.date == date }.flatMap { $0.clips.isEmpty ? nil : $0 }
        return VStack(alignment: .leading, spacing: 8) {
            Button {
                withAnimation(Theme.animation) {
                    if open { app.cut.openDays.remove(date) } else { app.cut.openDays.insert(date) }
                }
            } label: {
                HStack(spacing: 6) {
                    Image(systemName: "chevron.down").font(.system(size: 10, weight: .semibold))
                        .rotationEffect(.degrees(open ? 0 : -90)).foregroundStyle(Theme.text3)
                    Text(Fmt.day(date)).font(.system(size: 13, weight: .semibold)).foregroundStyle(Theme.text)
                    if note?.revised == true {
                        Text("审片后已改").font(.system(size: 10, weight: .medium)).foregroundStyle(Theme.text2)
                            .padding(.horizontal, 5).padding(.vertical, 1)
                            .background(RoundedRectangle(cornerRadius: 4).fill(Theme.fieldBG))
                    }
                    Spacer()
                    if let unused {
                        Text("\(unused.clips.count) 条 A-roll 没用").font(Theme.caption).foregroundStyle(Theme.text3)
                    }
                }
                .contentShape(Rectangle())
            }
            .buttonStyle(.plain)
            if open {
                if let note, !note.text.isEmpty {
                    Text(linked(note)).font(.system(size: 12)).foregroundStyle(Theme.text2).lineSpacing(3)
                        .tint(Theme.accent)
                        .textSelection(.enabled).fixedSize(horizontal: false, vertical: true)
                        .environment(\.openURL, OpenURLAction { url in
                            if let i = Int(url.lastPathComponent), let clips = note.clips, clips.indices.contains(i) {
                                play(clips[i].name, clips[i].path)
                            }
                            return .handled
                        })
                }
                if let unused { UnusedClips(day: unused) { play($0.name, $0.path, kept: $1) } }
            }
        }
        .padding(12)
        .background(RoundedRectangle(cornerRadius: Theme.rSmall).fill(Theme.card))
        .overlay(RoundedRectangle(cornerRadius: Theme.rSmall).strokeBorder(Theme.cardBorder))
    }

    /// The note with every clip it names as a link that plays it.
    private func linked(_ note: DayNote) -> AttributedString {
        var text = AttributedString(note.text)
        // Longest first: "9/13 A-0001" contains "A-0001".
        for (i, clip) in (note.clips ?? []).enumerated().sorted(by: { $0.element.name.count > $1.element.name.count }) {
            var from = text.startIndex
            while let r = text[from...].range(of: clip.name) {
                if text[r].link == nil { text[r].link = URL(string: "cutfinder-clip:/\(i)") }
                from = r.upperBound
            }
        }
        return text
    }
}

extension CutPlan {
    /// Every todo item with its day, in date order.
    var todoItems: [(date: String, text: String)] {
        (day_notes ?? []).flatMap { n in n.todo.map { (n.date, $0) } }
    }
}
