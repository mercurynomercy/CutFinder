import SwiftUI

/// Right-hand panel for the shot list: overview, what the user must act on,
/// and the director's current note for each day.
struct CutplanInspector: View {
    @Environment(AppState.self) private var app
    let plan: CutPlan
    let onClose: () -> Void
    @State private var collapsed: Set<String> = []

    var body: some View {
        VStack(spacing: 0) {
            HStack {
                Text("导演笔记").font(Theme.title).foregroundStyle(Theme.text)
                Spacer()
                IconButton(icon: "xmark", help: String(localized: "关闭"), action: onClose)
            }
            .padding(.horizontal, 16).frame(height: 56)
            Rectangle().fill(Theme.divider).frame(height: 1)
            ScrollView {
                VStack(alignment: .leading, spacing: 20) {
                    overview
                    todos
                    notes
                }
                .padding(16)
                .frame(maxWidth: .infinity, alignment: .leading)
            }
        }
        .background(Theme.panelBG)
    }

    // MARK: Overview

    private var overview: some View {
        let counts = plan.rollCounts
        return VStack(alignment: .leading, spacing: 8) {
            FieldLabel(title: String(localized: "本片概况"))
            HStack(spacing: 8) {
                stat(String(localized: "总时长"), Fmt.clock(plan.total_s))
                stat(String(localized: "镜头"), "\(plan.shots.count)")
                stat(String(localized: "天数"), "\(plan.shotDays.count)")
            }
            if !plan.shots.isEmpty {
                GeometryReader { geo in
                    HStack(spacing: 0) {
                        ForEach(counts.filter { $0.1 > 0 }, id: \.0) { roll, n in
                            Rectangle().fill(roll.color)
                                .frame(width: geo.size.width * CGFloat(n) / CGFloat(plan.shots.count))
                        }
                    }
                }
                .frame(height: 5).clipShape(Capsule())
            }
            Text((counts.filter { $0.1 > 0 }.map { "\($0.0.label) \($0.1)" } + [target]).joined(separator: " · "))
                .font(Theme.caption).foregroundStyle(Theme.text3)
        }
    }

    private var target: String {
        guard let lo = plan.target_min_s, let hi = plan.target_max_s else { return String(localized: "时长不限") }
        let range = String(localized: "目标 \(Fmt.clock(lo))–\(Fmt.clock(hi))")
        return plan.within_target ? range + " ✓" : range + " ⚠️"
    }

    private func stat(_ label: String, _ value: String) -> some View {
        VStack(alignment: .leading, spacing: 2) {
            Text(label).font(Theme.caption).foregroundStyle(Theme.text3)
            Text(value).font(.system(size: 15, weight: .semibold).monospacedDigit()).foregroundStyle(Theme.text)
        }
        .padding(.horizontal, 10).padding(.vertical, 8)
        .frame(maxWidth: .infinity, alignment: .leading)
        .background(RoundedRectangle(cornerRadius: Theme.rSmall).fill(Theme.card))
        .overlay(RoundedRectangle(cornerRadius: Theme.rSmall).strokeBorder(Theme.cardBorder))
    }

    // MARK: Todo

    @ViewBuilder private var todos: some View {
        let items = plan.todoItems
        if plan.day_notes != nil {
            VStack(alignment: .leading, spacing: 8) {
                FieldLabel(title: String(localized: "需要你处理"), trailing: items.isEmpty ? nil : "\(items.count)")
                if items.isEmpty {
                    Text("没有需要你处理的事").font(Theme.caption).foregroundStyle(Theme.text3)
                }
                ForEach(Array(items.enumerated()), id: \.offset) { _, item in
                    VStack(alignment: .leading, spacing: 6) {
                        Label { Text(item.text).fixedSize(horizontal: false, vertical: true) } icon: {
                            Image(systemName: "exclamationmark.triangle.fill").foregroundStyle(Theme.warning)
                        }
                        .font(.system(size: 12)).foregroundStyle(Theme.text)
                        .textSelection(.enabled)
                        Button {
                            app.cut.scrollToDay = item.date
                        } label: {
                            Text("\(Fmt.day(item.date)) · 定位到这一天 →")
                        }
                        .buttonStyle(.plain).font(Theme.caption).foregroundStyle(Theme.accent)
                        .padding(.leading, 22)
                    }
                    .padding(10).frame(maxWidth: .infinity, alignment: .leading)
                    .background(RoundedRectangle(cornerRadius: Theme.rSmall).fill(Theme.warning.opacity(0.08)))
                }
            }
        }
    }

    // MARK: Notes

    @ViewBuilder private var notes: some View {
        let dayNotes = (plan.day_notes ?? []).filter { !$0.text.isEmpty }
        if !dayNotes.isEmpty {
            VStack(alignment: .leading, spacing: 8) {
                FieldLabel(title: String(localized: "导演笔记"), trailing: String(localized: "按天 · 当前版本"))
                ForEach(dayNotes, id: \.date) { n in noteCard(n) }
            }
        } else if !plan.note.isEmpty {
            // Plans made before per-day notes kept one combined note.
            VStack(alignment: .leading, spacing: 8) {
                FieldLabel(title: String(localized: "导演笔记（旧版合并）"))
                Text(plan.note).font(.system(size: 12)).foregroundStyle(Theme.text2)
                    .textSelection(.enabled).fixedSize(horizontal: false, vertical: true)
            }
        }
    }

    private func noteCard(_ n: DayNote) -> some View {
        let open = !collapsed.contains(n.date)
        return VStack(alignment: .leading, spacing: 8) {
            Button {
                withAnimation(Theme.animation) {
                    if open { collapsed.insert(n.date) } else { collapsed.remove(n.date) }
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
                    Text("\(plan.shots.filter { $0.clip_date == n.date }.count) 个镜头")
                        .font(Theme.caption).foregroundStyle(Theme.text3)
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

    /// Shooting dates that have shots, in order.
    var shotDays: [String] {
        var seen = Set<String>()
        return shots.map(\.clip_date).filter { seen.insert($0).inserted }
    }

    var rollCounts: [(RollType, Int)] {
        [RollType.a, .b, .photo].map { r in (r, shots.filter { $0.roll == r.rawValue }.count) }
    }
}
