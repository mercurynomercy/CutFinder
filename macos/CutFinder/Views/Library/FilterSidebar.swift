import SwiftUI

/// Left column: roll type, month/day accordion, tag chips — all derived from the full clip list.
struct FilterSidebar: View {
    @Environment(AppState.self) private var app
    @State private var expandedMonths: Set<String> = []
    @State private var tagQuery = ""
    @State private var showAllTags = false

    private let tagLimit = 24

    var body: some View {
        @Bindable var app = app
        VStack(spacing: 0) {
            HStack {
                Text("筛选").font(Theme.title).foregroundStyle(Theme.text)
                Spacer()
                if app.filter.isActive {
                    Button("清除") { app.filter = ClipFilter() }.buttonStyle(.ghost)
                }
                IconButton(icon: "sidebar.left", help: String(localized: "隐藏筛选栏  ⌘\\")) {
                    withAnimation(Theme.animation) { app.showFilters = false }
                }
            }
            .padding(.horizontal, 14).padding(.top, 14).padding(.bottom, 8)

            ScrollView {
                VStack(alignment: .leading, spacing: 20) {
                    rollSection
                    dateSection
                    tagSection
                }
                .padding(.horizontal, 14).padding(.bottom, 16)
            }

            Rectangle().fill(Theme.divider).frame(height: 1)
            libraryFooter
        }
        .background(Theme.panelBG)
        .onChange(of: app.filter.day) { _, d in if let d { expandedMonths.insert(String(d.prefix(7))) } }
    }

    // MARK: Roll type

    private var rollSection: some View {
        VStack(alignment: .leading, spacing: 8) {
            FieldLabel(title: String(localized: "类型"))
            LazyVGrid(columns: [GridItem(.flexible(), spacing: 6), GridItem(.flexible(), spacing: 6)], spacing: 6) {
                rollButton(nil, String(localized: "全部"), "square.grid.2x2")
                ForEach(RollType.allCases, id: \.self) { r in rollButton(r, r.label, r.icon) }
            }
        }
    }

    private func rollButton(_ r: RollType?, _ title: String, _ icon: String) -> some View {
        let active = app.filter.roll == r
        let count = r == nil ? app.clips.count : app.clips.filter { $0.roll == r }.count
        return Button { app.filter.roll = r } label: {
            HStack(spacing: 5) {
                Image(systemName: icon).font(.system(size: 10))
                Text(title).font(.system(size: 12, weight: .medium))
                Spacer(minLength: 0)
                Text("\(count)").font(.system(size: 10)).opacity(0.7)
            }
            .foregroundStyle(active ? .white : Theme.text2)
            .padding(.horizontal, 8).frame(height: 28)
            .background(RoundedRectangle(cornerRadius: Theme.rSmall).fill(active ? Theme.accent : Theme.card))
            .overlay(RoundedRectangle(cornerRadius: Theme.rSmall).strokeBorder(active ? .clear : Theme.cardBorder))
            .contentShape(Rectangle())
        }
        .buttonStyle(.plain)
    }

    // MARK: Dates

    private var months: [(month: String, count: Int, days: [(day: String, count: Int)])] {
        var dayCounts: [String: Int] = [:]
        for c in app.clips { if let k = ISODate.dayKey(c.captureDate) { dayCounts[k, default: 0] += 1 } }
        let byMonth = Dictionary(grouping: dayCounts.keys.sorted(by: >)) { String($0.prefix(7)) }
        return byMonth.keys.sorted(by: >).map { m in
            let days = byMonth[m]!.map { ($0, dayCounts[$0]!) }
            return (m, days.reduce(0) { $0 + $1.1 }, days)
        }
    }

    private var dateSection: some View {
        VStack(alignment: .leading, spacing: 4) {
            FieldLabel(title: String(localized: "拍摄日期"))
            if months.isEmpty {
                Text("暂无日期").font(Theme.caption).foregroundStyle(Theme.text3)
            }
            ForEach(months, id: \.month) { m in
                let open = expandedMonths.contains(m.month)
                Button {
                    withAnimation(Theme.animation) {
                        if open { expandedMonths.remove(m.month) } else { expandedMonths.insert(m.month) }
                    }
                } label: {
                    HStack(spacing: 4) {
                        Image(systemName: "chevron.right").font(.system(size: 9, weight: .semibold))
                            .rotationEffect(.degrees(open ? 90 : 0))
                        Text(m.month).font(.system(size: 12))
                        Spacer()
                        Text("\(m.count)").font(.system(size: 11)).foregroundStyle(Theme.text3)
                    }
                    .foregroundStyle(Theme.text2)
                    .padding(.horizontal, 6).frame(height: 24)
                    .contentShape(Rectangle())
                }
                .buttonStyle(.plain)
                if open {
                    ForEach(m.days, id: \.day) { d in
                        let sel = app.filter.day == d.day
                        Button { app.filter.day = sel ? nil : d.day } label: {
                            HStack {
                                Text(d.day).font(.system(size: 12))
                                Spacer()
                                Text("\(d.count)").font(.system(size: 11)).foregroundStyle(Theme.text3)
                            }
                            .foregroundStyle(sel ? Theme.accent : Theme.text2)
                            .padding(.horizontal, 6).frame(height: 24)
                            .background(RoundedRectangle(cornerRadius: 6).fill(sel ? Theme.selectedBG : .clear))
                            .contentShape(Rectangle())
                        }
                        .buttonStyle(.plain)
                        .padding(.leading, 14)
                    }
                }
            }
        }
    }

    // MARK: Tags

    /// Most-used first, then alphabetical.
    private var allTags: [String] {
        var counts: [String: Int] = [:]
        for c in app.clips { for t in c.tagNames { counts[t, default: 0] += 1 } }
        return counts.keys.sorted { (counts[$0]!, $1) > (counts[$1]!, $0) }
    }

    private var tagSection: some View {
        let tags = allTags
        let q = tagQuery.trimmingCharacters(in: .whitespaces).lowercased()
        let matched = q.isEmpty ? tags : tags.filter { $0.lowercased().contains(q) }
        var visible = (showAllTags || !q.isEmpty) ? matched : Array(matched.prefix(tagLimit))
        if let sel = app.filter.tag, !visible.contains(sel), matched.contains(sel) { visible.insert(sel, at: 0) }

        return VStack(alignment: .leading, spacing: 8) {
            FieldLabel(title: String(localized: "标签"), trailing: tags.isEmpty ? nil : "\(tags.count)")
            if tags.isEmpty {
                Text("暂无标签").font(Theme.caption).foregroundStyle(Theme.text3)
            } else {
                if tags.count > tagLimit { SearchField(text: $tagQuery, placeholder: String(localized: "搜索标签")) }
                FlowLayout(spacing: 5) {
                    ForEach(visible, id: \.self) { t in
                        TagChip(name: t, selected: app.filter.tag == t)
                            .onTapGesture { app.filter.tag = app.filter.tag == t ? nil : t }
                            .help(t)
                    }
                }
                if visible.isEmpty { Text("没有匹配的标签").font(Theme.caption).foregroundStyle(Theme.text3) }
                if q.isEmpty && matched.count > tagLimit {
                    Button(showAllTags ? "收起" : "显示全部 \(matched.count) 个") { showAllTags.toggle() }
                        .buttonStyle(.ghost)
                }
            }
        }
    }

    // MARK: Library

    private var libraryFooter: some View {
        HStack(spacing: 8) {
            Image(systemName: "externaldrive").foregroundStyle(Theme.text3)
            VStack(alignment: .leading, spacing: 1) {
                Text("素材库").font(Theme.caption).foregroundStyle(Theme.text3)
                Text(app.libraryPath ?? "").font(.system(size: 11)).foregroundStyle(Theme.text2)
                    .lineLimit(1).truncationMode(.middle)
                    .help(app.libraryPath ?? "")
            }
            Spacer(minLength: 0)
            Button("切换") { app.chooseLibrary() }.buttonStyle(.ghost)
        }
        .padding(.horizontal, 14).padding(.vertical, 10)
    }
}
