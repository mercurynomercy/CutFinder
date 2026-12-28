import AppKit
import SwiftUI

/// Below the reply that made the rough cut: its length, what the user has to act
/// on, and how each day was cut.
struct DirectorNotes: View {
    @Environment(AppState.self) private var app
    let plan: CutPlan
    @State private var opened: Set<String> = []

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
            ForEach((plan.day_notes ?? []).filter { !$0.text.isEmpty }, id: \.date) { noteCard($0) }
            if (plan.day_notes ?? []).isEmpty, !plan.note.isEmpty {
                // Plans made before per-day notes kept one combined note.
                Text(plan.note).font(.system(size: 12)).foregroundStyle(Theme.text2)
                    .textSelection(.enabled).fixedSize(horizontal: false, vertical: true)
            }
        }
        .frame(maxWidth: 560, alignment: .leading)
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

    private func noteCard(_ n: DayNote) -> some View {
        let open = opened.contains(n.date)
        return VStack(alignment: .leading, spacing: 8) {
            Button {
                withAnimation(Theme.animation) {
                    if open { opened.remove(n.date) } else { opened.insert(n.date) }
                }
            } label: {
                HStack(spacing: 6) {
                    Image(systemName: "chevron.down").font(.system(size: 10, weight: .semibold))
                        .rotationEffect(.degrees(open ? 0 : -90)).foregroundStyle(Theme.text3)
                    Text(Fmt.day(n.date)).font(.system(size: 13, weight: .semibold)).foregroundStyle(Theme.text)
                    if n.revised {
                        Text("审片后已改").font(.system(size: 10, weight: .medium)).foregroundStyle(Theme.text2)
                            .padding(.horizontal, 5).padding(.vertical, 1)
                            .background(RoundedRectangle(cornerRadius: 4).fill(Theme.fieldBG))
                    }
                    Spacer()
                }
                .contentShape(Rectangle())
            }
            .buttonStyle(.plain)
            if open {
                Text(n.text).font(.system(size: 12)).foregroundStyle(Theme.text2).lineSpacing(3)
                    .textSelection(.enabled).fixedSize(horizontal: false, vertical: true)
            }
        }
        .padding(12)
        .background(RoundedRectangle(cornerRadius: Theme.rSmall).fill(Theme.card))
        .overlay(RoundedRectangle(cornerRadius: Theme.rSmall).strokeBorder(Theme.cardBorder))
    }
}

extension CutPlan {
    /// Every todo item with its day, in date order.
    var todoItems: [(date: String, text: String)] {
        (day_notes ?? []).flatMap { n in n.todo.map { (n.date, $0) } }
    }
}
